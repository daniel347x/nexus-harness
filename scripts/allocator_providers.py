"""Provider policy as data: one versioned file, ``config/allocator-providers.json`` (``allocator-providers/2``).

The payload proxy, seat allocator, usage readers and usage database read every provider-policy value from this one
file — maker families, the exact ``models`` catalog (maker family + declared integer ``window`` + optional ``pool_model``), declared
``background_work`` tables, display names, model variants and twins, Claude subscription plan tokens, company-facing
rules, peak-billing clocks and the unified provider refusal table
(codes first, headers first, provider words only where a provider gives no code). None of those values is a constant in
a script: change policy by changing the file, and every reader follows on its next run.

Version 2 adds the provider and billing catalog beside that policy: ``subscription_families`` (one row per billing
family: display names, its primary window, peak bump, DeepSeek pool and rate meter), ``providers`` (one row per built-in
meter: the OpenCode call provider it reads, its subscription family, account mode,
transport route, source label, allowed provider data, switch reason, credential kind, settings keys and static
capabilities), ``models`` (exact ``<provider>/<model>`` to maker-family, declared ``window``, and optional ``pool_model`` catalog), ``background_work`` (exact declared standing_roles, rows and launchers tables), and ``account_display_order``. A route's own facts moved to ``config/transport_routes.json``, so
``refusals.route_providers`` is retired and this module delegates it to :mod:`transport_routes`.

This module uses only the Python standard library so both ``proxy/oc_payload_proxy.py`` and ``scripts/`` import it
directly without extra dependencies.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from functools import lru_cache
import copy
import hashlib
import json
from pathlib import Path
import re
import time
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DATA_PATH = Path(__file__).resolve().parent.parent / "config" / "allocator-providers.json"
SCHEMA = "allocator-providers/2"
_REQUIRED = (
    "schema", "rules", "families", "models", "background_work", "family_display", "model_variants",
    "model_twins", "claude_subscription", "peak_clocks", "go_peak_models", "refusals",
)
_REQUIRED_V2 = ("subscription_families", "providers", "account_display_order")
_ACCOUNT_MODES = ("multi_login", "single_account", "single_or_cred", "credential_key", "ledger_estimate")
_PRIMARY_WINDOWS = (None, "weekly", "monthly", "5h")

_CODE_QUOTED_RE = re.compile(r'"code"\s*:\s*"([^"]+)"')
_CODE_NUMBER_RE = re.compile(r'"code"\s*:\s*"?(\d+)')
_BODY_FIELD_RE = {
    "code": re.compile(r'"code"\s*:\s*"([a-z0-9_.:-]+)"', re.I),
    "type": re.compile(r'"type"\s*:\s*"([a-z0-9_.:-]+)"', re.I),
}
_GENERIC_ERROR_TYPES = frozenset({"error", "api_error", "invalid_request_error", "server_error"})
_WINDOW_KIND_HOURS = {
    "rolling_5h": 5.0,
    "five_hour": 5.0,
    "5h": 5.0,
    "weekly": 168.0,
    "seven_day": 168.0,
    "weekly_all": 168.0,
    "weekly_scoped": 168.0,
    "monthly": 720.0,
    "daily": 24.0,
}


class ProviderDataError(RuntimeError):
    """The provider data file is missing or malformed; the message names the file and the field."""


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _zone(name: str, where: str, fail) -> None:
    """Fail unless `name` is a timezone a reader can resolve ("UTC" or an IANA name)."""
    if name == "UTC":
        return
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, ModuleNotFoundError):
        fail(where, f"{name!r} is not a timezone name (write UTC or an IANA name such as Asia/Singapore)")


def _validate(data, source: Path) -> None:
    """Check the file's shape and names, never its policy: a value this module cannot read fails loudly."""
    def fail(where: str, detail: str):
        raise ProviderDataError(f"{source}: {where}: {detail}")

    if not isinstance(data, dict):
        fail("data", "must be an object")
    for key in _REQUIRED:
        if key not in data:
            fail(key, "missing")
    for key in _REQUIRED_V2:
        if key not in data:
            fail(key, "missing")
    if data["schema"] != SCHEMA:
        fail("schema", f"must be {SCHEMA!r}, not {data['schema']!r}")

    families = data["families"]
    if not isinstance(families, list) or not families:
        fail("families", "must be a non-empty list of {family, keys} rows")
    names = []
    for index, row in enumerate(families):
        where = f"families[{index}]"
        if not isinstance(row, dict) or not isinstance(row.get("family"), str) or not row["family"]:
            fail(where, "must be an object with a family name")
        keys = row.get("keys")
        if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k for k in keys):
            fail(f"{where}.keys", "must be a non-empty list of substrings to match a model id")
        if any(key != key.lower() for key in keys):
            fail(f"{where}.keys", "must be lowercase: each is matched against a lowercased model id")
        if row["family"] in names:
            fail(f"{where}.family", f"{row['family']!r} appears twice")
        names.append(row["family"])

    models_catalog = data["models"]
    if not isinstance(models_catalog, dict) or not models_catalog:
        fail("models", "must be a non-empty object of '<provider>/<model>' to {family}")
    for model_id, entry in models_catalog.items():
        where = f"models.{model_id}"
        if (
            not isinstance(model_id, str)
            or not model_id
            or model_id != model_id.strip()
            or "#" in model_id
            or "/" not in model_id
        ):
            fail(where, "key must be '<provider>/<model>' with no #variant")
        provider_part, _, rest_part = model_id.partition("/")
        if not provider_part or not rest_part:
            fail(where, "key must be '<provider>/<model>' with non-empty provider and model")
        if not isinstance(entry, dict):
            fail(where, "must be an object with a declared family")
        fam = entry.get("family")
        if not isinstance(fam, str) or fam not in names:
            fail(f"{where}.family", f"{fam!r} is not a family in families")
        if "window" in entry:
            win = entry["window"]
            if type(win) is not int or win < 1:
                fail(f"{where}.window", f"must be a positive whole number, not {win!r}")
        if "pool_model" in entry:
            pm = entry["pool_model"]
            if not isinstance(pm, str) or not pm or pm != pm.strip():
                fail(f"{where}.pool_model", f"must be a non-empty trimmed string, not {pm!r}")

    bw = data["background_work"]
    if not isinstance(bw, dict) or set(bw.keys()) != {"standing_roles", "rows", "launchers"}:
        fail("background_work", "must be an object with exact keys standing_roles, rows and launchers")
    for section in ("standing_roles", "rows", "launchers"):
        table = bw[section]
        if not isinstance(table, dict) or not table:
            fail(f"background_work.{section}", "must be a non-empty object of identifier to true/false")
        for key, flag in table.items():
            if not isinstance(key, str) or not key or key != key.strip():
                fail(f"background_work.{section}.{key}", "identifier must be a non-empty trimmed string")
            if type(flag) is not bool:
                fail(f"background_work.{section}.{key}", "must be true or false")
    required_standing = {"role:primary", "role:inbox", "role:desk", "role:allocator"}
    standing_keys = set(bw["standing_roles"])
    if not all(k.startswith("role:") for k in standing_keys):
        fail("background_work.standing_roles", "every standing_role key must start with 'role:'")
    if not required_standing.issubset(standing_keys):
        missing = sorted(required_standing - standing_keys)
        fail("background_work.standing_roles", f"missing required standing roles: {missing!r}")

    family_display = data["family_display"]
    if not isinstance(family_display, dict) or not family_display:
        fail("family_display", "must be a non-empty object of family name to display label")
    for fam, label in family_display.items():
        if fam not in names or not isinstance(label, str) or not label:
            fail(f"family_display.{fam}", "must map a known family to a non-empty display label")

    variants = data["model_variants"]
    if (not isinstance(variants, dict) or not isinstance(variants.get("priority_suffix"), str)
            or not variants["priority_suffix"]
            or type(variants.get("dated_min_digits")) is not int or variants["dated_min_digits"] < 1):
        fail("model_variants", "must carry non-empty priority_suffix and positive integer dated_min_digits")

    twins = data["model_twins"]
    if (not isinstance(twins, dict)
            or not isinstance(twins.get("providers"), list) or not twins["providers"]
            or not isinstance(twins.get("openrouter_prefix"), str)
            or not isinstance(twins.get("prefix"), str) or not twins["prefix"]
            or not isinstance(twins.get("fallback_prefix"), str) or not twins["fallback_prefix"]
            or not isinstance(twins.get("exact"), dict)):
        fail("model_twins", "must carry providers, openrouter_prefix, prefix, fallback_prefix and exact")

    csub = data["claude_subscription"]
    if (not isinstance(csub, dict)
            or not isinstance(csub.get("max_plans"), list) or not csub["max_plans"]
            or not all(isinstance(x, str) and x == x.lower() for x in csub["max_plans"])
            or not isinstance(csub.get("api_key_auth_methods"), list) or not csub["api_key_auth_methods"]
            or not all(isinstance(x, str) and x == x.lower() for x in csub["api_key_auth_methods"])):
        fail("claude_subscription", "must carry lowercase lists max_plans and api_key_auth_methods")

    rules = data["rules"]
    if not isinstance(rules, dict) or not rules:
        fail("rules", "must be an object of rule name to the families it refuses")
    for name, members in rules.items():
        if not isinstance(members, list) or not all(isinstance(m, str) for m in members):
            fail(f"rules.{name}", "must be a list of family names")
        unknown = [m for m in members if m not in names]
        if unknown:
            fail(f"rules.{name}", f"{unknown[0]!r} is not a family in families")

    clocks = data["peak_clocks"]
    if not isinstance(clocks, dict):
        fail("peak_clocks", "must be an object of provider to its clock")
    for provider, clock in clocks.items():
        where = f"peak_clocks.{provider}"
        if not isinstance(clock, dict):
            fail(where, "must be an object")
        if not isinstance(clock.get("tz"), str):
            fail(f"{where}.tz", "must be a timezone name such as UTC or Asia/Singapore")
        _zone(clock["tz"], f"{where}.tz", fail)
        days = clock.get("days")
        if not isinstance(days, list) or not days or not all(type(day) is int and 0 <= day <= 6 for day in days):
            fail(f"{where}.days", "must be a list of weekdays, Monday 0 through Sunday 6")
        windows = clock.get("windows")
        if not isinstance(windows, list) or not windows:
            fail(f"{where}.windows", "must be a non-empty list of [start_hour, end_hour] pairs")
        for pair in windows:
            if (not isinstance(pair, list) or len(pair) != 2 or not all(type(hour) is int for hour in pair)
                    or not 0 <= pair[0] <= 24 or not 0 <= pair[1] <= 24 or pair[0] == pair[1]):
                fail(f"{where}.windows", f"{pair!r} is not an [HH, HH] pair of distinct hours")
        if not _number(clock.get("multiplier")) or clock["multiplier"] < 1:
            fail(f"{where}.multiplier", "must be a number of at least 1")
        if not isinstance(clock.get("label"), str) or not clock["label"]:
            fail(f"{where}.label", "must be the clock written out, as a person reads it")

    models = data["go_peak_models"]
    if not isinstance(models, list) or not all(isinstance(model, str) and model for model in models):
        fail("go_peak_models", "must be a list of model ids")

    refusals = data["refusals"]
    if not isinstance(refusals, dict):
        fail("refusals", "must be an object")
    if "route_providers" in refusals:
        fail("refusals.route_providers", "is retired: route names and provider ids live in config/transport_routes.json")
    for key in ("coarse_kinds", "providers"):
        if not isinstance(refusals.get(key), dict) or not refusals[key]:
            fail(f"refusals.{key}", "must be a non-empty object")
    if (not isinstance(refusals.get("refusal_statuses"), list)
            or not all(type(s) is int for s in refusals["refusal_statuses"])):
        fail("refusals.refusal_statuses", "must be a list of integer HTTP statuses")
    if (not isinstance(refusals.get("non_refusal_error_types"), list)
            or not all(isinstance(s, str) and s for s in refusals["non_refusal_error_types"])):
        fail("refusals.non_refusal_error_types", "must be a list of error type strings")
    for pname, spec in refusals["providers"].items():
        where = f"refusals.providers.{pname}"
        if not isinstance(spec, dict):
            fail(where, "must be an object")
        if "codes" in spec and not isinstance(spec["codes"], dict):
            fail(f"{where}.codes", "must be an object")
        if "bracket_codes" in spec:
            bcodes = spec["bracket_codes"]
            if not isinstance(bcodes, list) or not all(isinstance(c, str) and c for c in bcodes):
                fail(f"{where}.bracket_codes", "must be a list of non-empty strings")
            declared_codes = {k.lower() for k in (spec.get("codes") or {}) if isinstance(k, str)}
            for idx, token in enumerate(bcodes):
                if token.lower() not in declared_codes:
                    fail(f"{where}.bracket_codes[{idx}]", f"token {token!r} is not declared in {where}.codes")
        if "text" in spec:
            if not isinstance(spec["text"], list):
                fail(f"{where}.text", "must be a list of text-match rows")
            for idx, entry in enumerate(spec["text"]):
                if not isinstance(entry, dict) or not isinstance(entry.get("match"), str) or not entry["match"]:
                    fail(f"{where}.text[{idx}]", "must be an object with a non-empty match string")
        if "code_pattern" in spec:
            try:
                re.compile(spec["code_pattern"])
            except re.error as exc:
                fail(f"{where}.code_pattern", f"invalid regex ({exc})")
        for idx, hint in enumerate(spec.get("retry_hints") or []):
            if (not isinstance(hint, dict) or hint.get("kind") not in ("seconds", "iso_reset")
                    or not isinstance(hint.get("pattern"), str)):
                fail(f"{where}.retry_hints[{idx}]", "must carry kind (seconds|iso_reset) and regex pattern")
            try:
                re.compile(hint["pattern"])
            except re.error as exc:
                fail(f"{where}.retry_hints[{idx}].pattern", f"invalid regex ({exc})")

    _validate_subscription_families(data["subscription_families"], fail)
    _validate_account_display_order(data["account_display_order"], fail)
    _validate_providers(data["providers"], data["subscription_families"], fail)


def _validate_subscription_families(families, fail) -> None:
    """One billing family per subscription plan, with the window and pool facts every reader asks it for."""
    if not isinstance(families, dict) or not families:
        fail("subscription_families", "must be a non-empty object of family to its row")
    orders: set[int] = set()
    for name, row in families.items():
        where = f"subscription_families.{name}"
        if not isinstance(name, str) or not name:
            fail(where, "must be a non-empty family name")
        if not isinstance(row, dict):
            fail(where, "must be an object")
        for key in ("display_name", "short_name"):
            if not isinstance(row.get(key), str) or not row[key]:
                fail(f"{where}.{key}", "must be a non-empty display string")
        order = row.get("display_order")
        if type(order) is not int:
            fail(f"{where}.display_order", "must be a whole number")
        if order in orders:
            fail(f"{where}.display_order", f"{order} appears twice")
        orders.add(order)
        if row.get("primary_window") not in _PRIMARY_WINDOWS:
            fail(f"{where}.primary_window", "must be null, 'weekly', 'monthly' or '5h'")
        for key in ("peak_band_bump", "deepseek_pool"):
            if not isinstance(row.get(key), bool):
                fail(f"{where}.{key}", "must be true or false")
        aliases = row.get("aliases")
        if not isinstance(aliases, list) or not all(isinstance(a, str) and a for a in aliases):
            fail(f"{where}.aliases", "must be a list of alternative names")
        meter = row.get("rate_meter")
        if meter is not None:
            if not isinstance(meter, dict):
                fail(f"{where}.rate_meter", "must be null or a {meter_provider, window} object")
            for key in ("meter_provider", "window"):
                if not isinstance(meter.get(key), str) or not meter[key]:
                    fail(f"{where}.rate_meter.{key}", "must be a non-empty string")


def _validate_account_display_order(order, fail) -> None:
    """The order account labels are shown in, oldest evidence first."""
    if not isinstance(order, list) or not order or not all(isinstance(name, str) and name for name in order):
        fail("account_display_order", "must be a non-empty list of account label names")


def _validate_providers(providers, families, fail) -> None:
    """One row per built-in meter: the provider it reads, its family, account mode and static capabilities."""
    if not isinstance(providers, dict) or not providers:
        fail("providers", "must be a non-empty object of meter id to its row")
    capabilities_keys = ("quota_kind", "read_usage", "renew", "switch_modes", "running_account_semantics",
                         "switch_spends_quota", "at_limit", "concurrency_limit", "model_families")
    for meter_id, row in providers.items():
        where = f"providers.{meter_id}"
        if not isinstance(row, dict):
            fail(where, "must be an object")
        call_provider = row.get("call_provider")
        if call_provider is not None and (not isinstance(call_provider, str) or not call_provider):
            fail(f"{where}.call_provider", "must be the OpenCode provider id it reads, or null")
        family = row.get("subscription_family")
        if family is not None and (not isinstance(family, str) or family not in families):
            fail(f"{where}.subscription_family", "must be null or a family in subscription_families")
        if row.get("account_mode") not in _ACCOUNT_MODES:
            fail(f"{where}.account_mode", f"must be one of {', '.join(_ACCOUNT_MODES)}")
        for key in ("transport_route", "switch_unsupported_reason"):
            if row.get(key) is not None and not isinstance(row[key], str):
                fail(f"{where}.{key}", "must be a string or null")
        if not isinstance(row.get("source_label"), str) or not row["source_label"]:
            fail(f"{where}.source_label", "must name where the meter reads from")
        allowed = row.get("allowed_provider_data")
        if not isinstance(allowed, list) or not all(isinstance(a, str) and a for a in allowed):
            fail(f"{where}.allowed_provider_data", "must be a list of provider-data keys")
        if not isinstance(row.get("credential_kind"), str) or not row["credential_kind"]:
            fail(f"{where}.credential_kind", "must name the credential kind")
        keys = row.get("settings_keys")
        if not isinstance(keys, list) or not all(isinstance(k, str) and k for k in keys):
            fail(f"{where}.settings_keys", "must be a list of account settings keys")
        caps = row.get("capabilities")
        if not isinstance(caps, dict):
            fail(f"{where}.capabilities", "must be an object")
        for key in capabilities_keys:
            if key not in caps:
                fail(f"{where}.capabilities.{key}", "missing")
        if not isinstance(caps["read_usage"], bool):
            fail(f"{where}.capabilities.read_usage", "must be true or false")
        modes = caps["switch_modes"]
        if not isinstance(modes, list) or not all(isinstance(m, str) and m for m in modes):
            fail(f"{where}.capabilities.switch_modes", "must be a list of switch mode names")
        fams = caps["model_families"]
        if not isinstance(fams, list) or not all(isinstance(m, str) and m for m in fams):
            fail(f"{where}.capabilities.model_families", "must be a list of model-family prefixes")
        limit = caps["concurrency_limit"]
        if limit is not None and (type(limit) is not int or limit < 1):
            fail(f"{where}.capabilities.concurrency_limit", "must be a positive whole number or null")
        start_gate = caps.get("start_gate")
        if start_gate is not None:
            if start_gate != "unclosed_sessions":
                fail(f"{where}.capabilities.start_gate", "must be 'unclosed_sessions' or null")
            if type(limit) is not int or limit < 1:
                fail(
                    f"{where}.capabilities.concurrency_limit",
                    "start_gate='unclosed_sessions' requires a positive whole number concurrency_limit",
                )


# @beacon[
#   id=allocator-providers@load_provider_data,
#   slice_labels=opc-allocator,opc-runtime-code,opc-provider-billing,
#   kind=ast,
#   comment=Reads and shape-checks the one provider-policy data file (config/allocator-providers.json, cached per process via lru_cache): maker families, the exact models catalog (maker family, optional declared integer window, and optional trimmed pool_model), background_work ({standing_roles, rows, launchers}), display names, model variants and twins, Claude subscription tokens, rules, peak clocks, the unified provider refusal table, and the v2 subscription_families, providers (including optional capabilities.start_gate) and account_display_order catalog behind every billing, account and route reader.,
# ]
@lru_cache(maxsize=8)
def load_provider_data(path: str | Path | None = None) -> dict:
    """The provider table from `path` (default ``config/allocator-providers.json``), validated, as plain JSON data."""
    source = Path(path) if path is not None else DATA_PATH
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ProviderDataError(f"{source}: no provider data file") from None
    except OSError as exc:
        raise ProviderDataError(f"{source}: cannot read provider data file ({exc})") from None
    except ValueError as exc:
        raise ProviderDataError(f"{source}: not JSON ({exc})") from None
    _validate(data, source)
    return data


def background_work(*, path: str | Path | None = None) -> dict[str, dict[str, bool]]:
    """Return a fresh copy of the declared ``background_work`` table (``standing_roles``, ``rows``, ``launchers``)."""
    return copy.deepcopy(load_provider_data(path)["background_work"])


def declared_rows(*, path: str | Path | None = None) -> dict[str, bool]:
    """Return a fresh copy of the sole codebook row table ``background_work.rows``."""
    return copy.deepcopy(load_provider_data(path)["background_work"]["rows"])


# @beacon[
#   id=allocator-providers@validate_row,
#   slice_labels=opc-allocator,opc-agents-prompts,
#   kind=ast,
#   comment=Sole shared validator for sessions.row codebook membership against config/allocator-providers.json background_work.rows: returns bool (True=background, False=foreground) and raises ValueError on any non-string or undeclared code.,
# ]
def validate_row(
    value: object,
    *,
    path: str | Path | None = None,
    rows: Mapping[str, bool] | None = None,
    where: str = "row",
) -> bool:
    """Validate one codebook row against ``background_work.rows``; return its background flag or raise ValueError."""
    table = rows if rows is not None else load_provider_data(path)["background_work"]["rows"]
    if not isinstance(value, str) or value not in table:
        raise ValueError(
            f"undeclared_background_row: {where}={value!r} is not declared in background_work.rows "
            "(run `oc.sh seat rows` for valid codes)"
        )
    return bool(table[value])


# ---------------------------------------------------------------------------- subscription & billing catalog

def _provider_row(meter_or_call_id, data: dict) -> tuple[str | None, dict | None]:
    """(meter id, provider row) for a built-in meter id or the OpenCode call provider it reads."""
    providers = data["providers"]
    row = providers.get(meter_or_call_id)
    if isinstance(row, dict):
        return meter_or_call_id, row
    for meter_id, candidate in providers.items():
        if isinstance(candidate, dict) and candidate.get("call_provider") == meter_or_call_id:
            return meter_id, candidate
    return None, None


def subscription_providers(*, path: str | Path | None = None) -> tuple[str, ...]:
    """The built-in meter ids, in catalog order."""
    return tuple(load_provider_data(path)["providers"])


def provider_spec(meter_or_call_id: str, *, path: str | Path | None = None) -> dict[str, Any]:
    """One provider row, looked up by meter id or by the OpenCode call provider it reads; KeyError when unknown."""
    _, row = _provider_row(meter_or_call_id, load_provider_data(path))
    if row is None:
        raise KeyError(meter_or_call_id)
    return copy.deepcopy(row)


# @beacon[
#   id=allocator-providers@pool_start_gate,
#   slice_labels=opc-basic,opc-allocator,opc-pool-choice,
#   kind=ast,
#   comment=Exact lookup of the provider entry whose subscription_family matches pool and whose capabilities declare start_gate='unclosed_sessions', returning its positive integer concurrency_limit or None when ungated; raises ProviderDataError on an unreadable table or missing/non-positive limit with zero default.,
# ]
def pool_start_gate(pool: str, *, path: str | Path | None = None) -> int | None:
    """Return the declared unclosed_sessions concurrency limit for `pool` (provider subscription_family), or None."""
    data = load_provider_data(path)
    if not isinstance(pool, str) or not pool:
        return None
    for meter_id, row in data["providers"].items():
        if not isinstance(row, dict) or row.get("subscription_family") != pool:
            continue
        caps = row.get("capabilities")
        if not isinstance(caps, dict):
            continue
        if caps.get("start_gate") == "unclosed_sessions":
            limit = caps.get("concurrency_limit")
            if type(limit) is not int or limit < 1:
                raise ProviderDataError(
                    f"providers.{meter_id}.capabilities.concurrency_limit: "
                    f"start_gate='unclosed_sessions' requires a positive integer limit, got {limit!r}"
                )
            return limit
    return None


# @beacon[
#   id=allocator-providers@pool_for_model,
#   slice_labels=opc-allocator,opc-pool-choice,
#   kind=ast,
#   comment=Exact lookup mapping an OpenCode model id (stripping optional #variant) to its declared provider subscription_family in config/allocator-providers.json, or None when undeclared; zero substring heuristics and zero native quick-worker fallback.,
# ]
def pool_for_model(model_id: str | None, *, path: str | Path | None = None) -> str | None:
    """Return the declared OpenCode subscription pool (`subscription_family`) for `model_id`, or None."""
    if not isinstance(model_id, str):
        return None
    bare = model_id.split("#", 1)[0].strip()
    if "/" not in bare:
        return None
    call_provider, model_tail = bare.split("/", 1)
    if not call_provider or not model_tail:
        return None
    mapping = {
        row["call_provider"]: row["subscription_family"]
        for row in load_provider_data(path)["providers"].values()
        if isinstance(row, dict) and row.get("call_provider") and row.get("subscription_family")
    }
    return mapping.get(call_provider)


def is_openrouter_cash_model(model_id: str | None, *, path: str | Path | None = None) -> bool:
    """Return True strictly when `model_id` maps to the declared OpenRouter cash pool."""
    return pool_for_model(model_id, path=path) == "openrouter"


def meter_families(*, path: str | Path | None = None) -> dict[str, str]:
    """{meter id: its subscription family} for every meter that bills against a plan."""
    return {meter_id: row["subscription_family"]
            for meter_id, row in load_provider_data(path)["providers"].items() if row["subscription_family"]}


def call_families(*, include_native: bool = True, path: str | Path | None = None) -> dict[str, str]:
    """{OpenCode call provider: its subscription family}; optionally the native quick-worker backends too."""
    result = {row["call_provider"]: row["subscription_family"]
              for row in load_provider_data(path)["providers"].values()
              if row.get("call_provider") and row["subscription_family"]}
    if include_native:
        import oc_backend
        native = oc_backend.native_quick_workers()
        for row in (native or {}).values():
            if isinstance(row, dict) and row.get("backend") and row.get("family"):
                result[row["backend"]] = row["family"]
    return result


def primary_windows(*, path: str | Path | None = None) -> dict[str, str]:
    """{subscription family: its primary quota window} for the families that have one."""
    return {family: row["primary_window"]
            for family, row in load_provider_data(path)["subscription_families"].items()
            if row["primary_window"] is not None}


def peak_families(*, path: str | Path | None = None) -> frozenset[str]:
    """The families whose peak clocks raise the multiplier."""
    return frozenset(family for family, row in load_provider_data(path)["subscription_families"].items()
                     if row["peak_band_bump"])


# @beacon[
#   id=allocator-providers@deepseek_pools,
#   slice_labels=opc-allocator,opc-pool-choice,
#   kind=ast,
#   comment=The subscription families that draw on the shared DeepSeek capacity pools (deepseek_pool in config/allocator-providers.json): ollama, go, cmdcode and opendesign at the pin.,
# ]
def deepseek_pools(*, path: str | Path | None = None) -> frozenset[str]:
    """The families that draw on the shared DeepSeek capacity pools."""
    return frozenset(family for family, row in load_provider_data(path)["subscription_families"].items()
                     if row["deepseek_pool"])


def family_aliases(*, path: str | Path | None = None) -> dict[str, str]:
    """{written alternative name: its subscription family}."""
    return {alias: family for family, row in load_provider_data(path)["subscription_families"].items()
            for alias in row["aliases"]}


def subscription_family_display(*, path: str | Path | None = None) -> dict[str, dict[str, Any]]:
    """The subscription-family rows in the order they are shown."""
    families = load_provider_data(path)["subscription_families"]
    return {family: copy.deepcopy(families[family])
            for family in sorted(families, key=lambda name: families[name]["display_order"])}


def account_display_order(*, path: str | Path | None = None) -> tuple[str, ...]:
    """The order account labels are shown in."""
    return tuple(load_provider_data(path)["account_display_order"])


def rate_meters(*, path: str | Path | None = None) -> dict[str, tuple[str, str]]:
    """{call provider: (the provider its rate meter reads, that meter's window)}."""
    data = load_provider_data(path)
    families = data["subscription_families"]
    result: dict[str, tuple[str, str]] = {}
    for row in data["providers"].values():
        call_provider = row.get("call_provider")
        if not call_provider or not row["subscription_family"]:
            continue
        meter = (families[row["subscription_family"]] or {}).get("rate_meter")
        if isinstance(meter, dict):
            result[call_provider] = (meter["meter_provider"], meter["window"])
    return result


# @beacon[
#   id=allocator-providers@normalize_billing_account,
#   slice_labels=opc-allocator,opc-provider-billing,opc-usage-store,
#   kind=ast,
#   comment=The one billing-account normaliser: resolves the provider by meter id or OpenCode call provider, strips a redundant own-prefix from the label, returns (billing_provider, None, 'not_recorded') with zero single-account default on an absent account, and classifies explicit labels (env_key, credential_key, multi_login, single_account, legacy_raw) from config/allocator-providers.json.,
# ]
def normalize_billing_account(provider: str | None, raw_account: str | None, *,
                              path: str | Path | None = None) -> tuple[str | None, str | None, str]:
    """(billing provider, account label, how the label was decided) for one call's provider and raw account."""
    data = load_provider_data(path)
    meter_id, spec = _provider_row(provider, data) if isinstance(provider, str) and provider else (None, None)
    billing_provider = spec["call_provider"] if spec is not None else provider
    raw = raw_account.strip() if isinstance(raw_account, str) and raw_account.strip() else None

    label = raw
    if label is not None and spec is not None:
        for prefix in (meter_id, spec.get("call_provider")):
            if isinstance(prefix, str) and prefix and label.startswith(prefix + ":"):
                label = label[len(prefix) + 1:]
                break

    if label is None:
        return billing_provider, None, "not_recorded"
    return billing_provider, label, _billing_account_kind(label, spec)


def _billing_account_kind(label: str, spec: dict | None) -> str:
    if label.startswith("env:") or label == "env":
        return "env_key"
    if label.startswith("cred_"):
        return "credential_key"
    if spec is not None:
        mode = spec["account_mode"]
        if mode == "multi_login":
            return "multi_login"
        if mode == "single_account":
            return "single_account"
        if mode == "credential_key":
            return "credential_key"
        if mode == "single_or_cred":
            return "credential_key"
    return "legacy_raw"


# @beacon[
#   id=allocator-providers@parse_account_filter,
#   slice_labels=opc-allocator,opc-provider-billing,opc-usage-store,
#   kind=ast,
#   comment=Turns a user's account filter into billing-provider/billing-account-label pairs from config/allocator-providers.json: "provider:label" resolves the provider by meter id or call provider and keeps the label, an unknown prefix is passed through rather than dropped, and a bare label filters on the label alone.,
# ]
def parse_account_filter(spec: str | None, *, path: str | Path | None = None) -> list[tuple[str, str]]:
    """One account filter ("go:main", "xai:work", "main") as (field, value) pairs for a usage query."""
    if not isinstance(spec, str) or not spec.strip():
        return []
    text = spec.strip()
    if ":" not in text:
        return [("billing_account_label", text)]
    prefix, label = text.split(":", 1)
    _, row = _provider_row(prefix, load_provider_data(path))
    if row is not None and row.get("call_provider"):
        return [("billing_provider", row["call_provider"]), ("billing_account_label", label)]
    return [("billing_provider", prefix), ("billing_account_label", label)]


# @beacon[
#   id=allocator-providers@descriptor_dict,
#   slice_labels=opc-allocator,opc-provider-billing,opc-pane,
#   kind=ast,
#   comment=Exports the v2 provider catalog as plain JSON (schema, subscription_families, providers, account_display_order) so one reader can publish it whole without reaching into the file.,
# ]
def descriptor_dict(*, path: str | Path | None = None) -> dict[str, Any]:
    """The provider and billing catalog as a JSON-serialisable description."""
    data = load_provider_data(path)
    return {
        "schema": data["schema"],
        "subscription_families": copy.deepcopy(data["subscription_families"]),
        "providers": copy.deepcopy(data["providers"]),
        "account_display_order": list(data["account_display_order"]),
    }


# ---------------------------------------------------------------------------- unified provider refusal table

# @beacon[
#   id=allocator-providers@route_providers,
#   slice_labels=opc-basic,opc-allocator,opc-provider-billing,
#   kind=ast,
#   comment=Reads the proxy route table from config/transport_routes.json (never a copy in this file) mapping route names to stored provider ids.,
# ]
def route_providers() -> dict[str, str]:
    """Proxy route name → stored provider id."""
    from transport_routes import route_providers as _routes

    return _routes()


def route_provider(name: str | None) -> str | None:
    """Map a proxy route name to its canonical stored provider id (pass-through when already canonical)."""
    if name is None:
        return None
    return route_providers().get(name, name)


def provider_route(provider: str | None) -> str | None:
    """Map a canonical stored provider id to its proxy route name, or None."""
    if provider is None:
        return None
    for route_name, stored in route_providers().items():
        if stored == provider:
            return route_name
    return None


def _refusal_spec(provider: str | None) -> tuple[str | None, dict | None]:
    if not provider:
        return None, None
    refusals = load_provider_data()["refusals"]
    canonical = route_providers().get(provider, provider)
    providers = refusals["providers"]
    if canonical in providers:
        return canonical, providers[canonical]
    for pname, spec in providers.items():
        if canonical in (spec.get("aliases") or ()):
            return pname, spec
    return canonical, None


def _lookup_code_entry(spec: dict | None, code: str | None) -> tuple[str | None, dict | None]:
    if not spec or not code:
        return None, None
    codes = spec.get("codes") or {}
    if code in codes:
        return code, codes[code]
    low = code.lower()
    for key, entry in codes.items():
        if key.lower() == low:
            return key, entry
    return None, None


def _json_error_fields(text: str) -> tuple[list[str], list[str]]:
    """Extract structured (codes, types) from a JSON error envelope, preferring nested error.* over top-level."""
    codes: list[str] = []
    types: list[str] = []
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return codes, types
    if not isinstance(parsed, dict):
        return codes, types
    sources = []
    err = parsed.get("error")
    if isinstance(err, dict):
        sources.append(err)
    sources.append(parsed)
    for obj in sources:
        val = obj.get("code")
        if val is not None and not isinstance(val, bool) and isinstance(val, (str, int)):
            sval = str(val).strip()
            if sval and sval not in codes:
                codes.append(sval)
        tval = obj.get("type")
        if isinstance(tval, str) and tval.strip():
            st = tval.strip()
            if st not in types:
                types.append(st)
    return codes, types


def _matching_pattern_codes(text: str, pattern: str) -> list[str]:
    rx = re.compile(pattern)
    found: set[str] = set()
    jcodes, _ = _json_error_fields(text)
    for c in jcodes:
        if rx.fullmatch(c):
            found.add(c)
    if not found:
        for c in re.findall(r'"code"\s*:\s*"?(\d+)', text):
            if rx.fullmatch(c):
                found.add(c)
    return sorted(found)


def _bracket_code(text: str, spec: dict | None) -> str | None:
    candidates = (spec.get("bracket_codes") or ()) if spec else ()
    if not candidates:
        candidates = [
            code
            for p in load_provider_data()["refusals"]["providers"].values()
            for code in (p.get("bracket_codes") or ())
        ]
    if not candidates:
        return None
    low = text.lower()
    for candidate in candidates:
        if f"[{candidate.lower()}]" in low:
            return candidate
    return None


def _raw_body_code(text: str) -> str | None:
    """First explicit JSON code or type (parsed JSON first, truncated-peek regex fallback)."""
    jcodes, jtypes = _json_error_fields(text)
    if jcodes:
        return jcodes[0].lower()
    if jtypes:
        return jtypes[0].lower()
    low = text.lower()
    for field in ("code", "type"):
        m = _BODY_FIELD_RE[field].search(low)
        if m:
            return m.group(1)
    return None


# @beacon[
#   id=allocator-providers@extract_provider_code,
#   slice_labels=opc-basic,opc-allocator,opc-provider-billing,
#   kind=ast,
#   comment=Single provider refusal code extractor shared by the payload proxy and usage ledger: reads parsed JSON error.code/error.type first, then provider bracket labels and truncated-peek regex fallbacks, falling back to table markers only where the provider supplies no code.,
# ]
def extract_provider_code(
    body: str | None,
    *,
    provider: str | None = None,
    status: int | None = None,
    proxy_markers: bool = False,
) -> str | None:
    """Extract the provider's own refusal code or typed marker from an error body string."""
    text = body or ""
    canonical, spec = _refusal_spec(provider)
    low = text.lower()

    if spec and spec.get("code_pattern"):
        matched = _matching_pattern_codes(text, spec["code_pattern"])
        return matched[0] if matched else None

    if canonical == "opencode-go":
        if status == 402:
            return spec.get("payment_required_code")
        jcodes, jtypes = _json_error_fields(text)
        for val in (*jcodes, *jtypes):
            key, entry = _lookup_code_entry(spec, val)
            if entry is not None:
                return entry.get("canonical_code") or key
        bcode = _bracket_code(text, spec)
        if bcode:
            return bcode
        for row in spec.get("text") or ():
            if row["match"] in low and row.get("marker"):
                return row["marker"]
        return None

    if canonical == "kimi-code-plan-global":
        jcodes, jtypes = _json_error_fields(text)
        for val in (*jcodes, *jtypes):
            key, entry = _lookup_code_entry(spec, val)
            if entry is not None and not entry.get("ambiguous"):
                return entry.get("canonical_code") or key
        return None

    if spec and spec.get("proxy_mode") == "all_errors":
        raw = _raw_body_code(text)
        if raw:
            return raw
        if proxy_markers:
            for row in spec.get("text") or ():
                if row["match"] in low and row.get("marker"):
                    return row["marker"]
            if status == 402 and spec.get("payment_required_code"):
                return spec["payment_required_code"]
        return None

    # Generic / usage-ledger extraction across any provider body.
    jcodes, jtypes = _json_error_fields(text)
    if jcodes:
        return jcodes[0]
    for t in jtypes:
        if t.lower() not in _GENERIC_ERROR_TYPES:
            return t
    found = _CODE_QUOTED_RE.search(text) or _CODE_NUMBER_RE.search(text)
    if found:
        return found.group(1)
    bcode = _bracket_code(text, None)
    if bcode:
        return bcode
    go_spec = load_provider_data()["refusals"]["providers"].get("opencode-go") or {}
    for row in go_spec.get("text") or ():
        if row["match"] in low and row.get("marker"):
            # Skip generic "usage limit" for non-Go providers when provider is unspecified.
            if provider is None and row["match"] == "usage limit":
                continue
            return row["marker"]
    return None


# @beacon[
#   id=allocator-providers@extract_structured_refusal_code,
#   slice_labels=opc-allocator,opc-provider-billing,
#   kind=ast,
#   comment=Strict F3 HTTP 400 structured refusal-code extractor (design/03.10:39): accepts only strict parsed JSON error.code/error.type/code/type declared in refusals.providers[call_provider].codes or an exact leading [token] declared in both bracket_codes and codes for call_provider; zero legacy regex, text-substring, or cross-provider fallback.,
# ]
def extract_structured_refusal_code(
    body: str | None,
    *,
    call_provider: str | None,
    path: str | Path | None = None,
) -> str | None:
    """Strict structured HTTP 400 refusal code extractor (Design §3.10.2; zero prose/regex/cross-provider fallback)."""
    if not isinstance(call_provider, str) or not call_provider.strip():
        return None
    if not isinstance(body, str) or not body.strip():
        return None

    target = call_provider.strip()
    providers_map = load_provider_data(path)["refusals"]["providers"]
    spec: dict | None = providers_map.get(target)
    if spec is None:
        for candidate_spec in providers_map.values():
            if target in (candidate_spec.get("aliases") or ()):
                spec = candidate_spec
                break
    if spec is None:
        return None

    # Check (i): strict parsed JSON dict only (error.code, error.type, top-level code, top-level type).
    parsed: Any = None
    try:
        parsed = json.loads(body)
    except (ValueError, TypeError, RecursionError):
        parsed = None
    if isinstance(parsed, dict):
        candidates: list[Any] = []
        err = parsed.get("error")
        if isinstance(err, dict):
            candidates.append(err.get("code"))
            candidates.append(err.get("type"))
        candidates.append(parsed.get("code"))
        candidates.append(parsed.get("type"))
        for val in candidates:
            if val is None or isinstance(val, bool) or not isinstance(val, (str, int)):
                continue
            sval = str(val).strip()
            if not sval:
                continue
            key, entry = _lookup_code_entry(spec, sval)
            if entry is not None:
                return str(entry.get("canonical_code") or key)
        return None

    # Check (ii): exact leading [<token>] declared in BOTH bracket_codes and codes for THIS call_provider only.
    stripped = body.lstrip()
    if stripped.startswith("["):
        end = stripped.find("]")
        if end > 1:
            token = stripped[1:end]
            bracket_low = {
                b.lower()
                for b in (spec.get("bracket_codes") or ())
                if isinstance(b, str) and b
            }
            if token.lower() in bracket_low:
                key, entry = _lookup_code_entry(spec, token)
                if entry is not None:
                    return str(entry.get("canonical_code") or key)
    return None


# @beacon[
#   id=allocator-providers@proxy_refusal_kind,
#   slice_labels=opc-basic,opc-allocator,opc-provider-billing,opc-proxy-plugins,
#   kind=ast,
#   comment=Single proxy refusal classifier backed by config/allocator-providers.json: decides retry-briefly versus pass-through using the provider's typed code first and table words only where a provider gives no decisive code; never decides success.,
# ]
def proxy_refusal_kind(route_name: str, status: int | None, text: str) -> str:
    """Classify one provider error body for the payload proxy from the unified refusal table."""
    _, spec = _refusal_spec(route_name)
    if not spec:
        return "other"
    mode = spec.get("proxy_mode")
    low = (text or "").lower()

    if mode == "429_only":
        if spec.get("code_pattern"):
            codes = _matching_pattern_codes(text, spec["code_pattern"])
            for c in codes:
                _, entry = _lookup_code_entry(spec, c)
                if entry and entry.get("proxy") == "fair_use":
                    return "fair_use"
            for row in spec.get("text") or ():
                if not row.get("only_without_code") and row.get("proxy") == "fair_use" and row["match"] in low:
                    return "fair_use"
            if codes:
                all_transient = all(
                    (_lookup_code_entry(spec, c)[1] or {}).get("proxy") == "transient"
                    for c in codes
                )
                return "transient" if all_transient else spec.get("unknown_code_proxy_kind", "account_limit")
            for row in spec.get("text") or ():
                if row["match"] in low and row.get("proxy"):
                    return row["proxy"]
            return "account_limit" if low.strip() else "unreadable"

        jcodes, jtypes = _json_error_fields(text)
        for val in (*jcodes, *jtypes):
            _, entry = _lookup_code_entry(spec, val)
            if entry and not entry.get("ambiguous") and entry.get("proxy"):
                return entry["proxy"]
        for row in spec.get("text") or ():
            if row["match"] in low and row.get("proxy"):
                return row["proxy"]
        return "account_limit" if low.strip() else "unreadable"

    if mode == "all_errors":
        if status == 402:
            return "account_limit"
        jcodes, jtypes = _json_error_fields(text)
        extracted = [*jcodes, *jtypes]
        bcode = _bracket_code(text, spec)
        if bcode:
            extracted.append(bcode)
        raw = _raw_body_code(text)
        if raw and raw not in {v.lower() for v in extracted}:
            extracted.append(raw)

        # Decisive provider codes win immediately (account_limit/risk_control before capacity).
        decisive_capacity = False
        ambiguous_proxy: str | None = None
        for val in extracted:
            _, entry = _lookup_code_entry(spec, val)
            if not entry or not entry.get("proxy"):
                continue
            if entry.get("ambiguous"):
                ambiguous_proxy = ambiguous_proxy or entry["proxy"]
            elif entry["proxy"] in ("account_limit", "risk_control", "fair_use"):
                return entry["proxy"]
            else:
                decisive_capacity = True
        if decisive_capacity:
            return "capacity"

        # Table text fallback only when no decisive provider code answered (table lists stop signs first).
        for row in spec.get("text") or ():
            if row["match"] in low and row.get("proxy"):
                return row["proxy"]
        if ambiguous_proxy:
            return ambiguous_proxy
        return "other"

    return "other"


# @beacon[
#   id=allocator-providers@body_retry_after_seconds,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Reads provider body retry-wait hints from config/allocator-providers.json only after HTTP Retry-After headers are absent.,
# ]
def body_retry_after_seconds(text: str, *, route: str | None = None, now: float | None = None) -> float | None:
    """Seconds from a provider's declared body retry hint when Retry-After headers were absent."""
    low = (text or "").lower()
    if not low:
        return None
    if route is not None:
        _, spec = _refusal_spec(route)
        specs = [spec] if spec else []
    else:
        specs = list(load_provider_data()["refusals"]["providers"].values())
    for spec in specs:
        for hint in spec.get("retry_hints") or ():
            m = re.search(hint["pattern"], low)
            if not m:
                continue
            if hint["kind"] == "seconds":
                return float(m.group(1))
            if hint["kind"] == "iso_reset":
                try:
                    ts = datetime.fromisoformat(m.group(1).upper().replace("Z", "+00:00")).timestamp()
                    ref = time.time() if now is None else now
                    return max(0.0, ts - ref)
                except ValueError:
                    pass
    return None


# @beacon[
#   id=allocator-providers@classify_refusal,
#   slice_labels=opc-basic,opc-allocator,opc-provider-billing,opc-usage-store,
#   kind=ast,
#   comment=Single refusal-log classifier backed by config/allocator-providers.json: provider code first, then table text where no decisive code exists, then proxy coarse kind, then HTTP status; unknown values stay other.,
# ]
def classify_refusal(provider, status=None, code=None, text="", coarse=None) -> str:
    """Classify one refusal event into the ledger's refusal kind from the unified provider table."""
    refusals = load_provider_data()["refusals"]
    canonical, spec = _refusal_spec(provider)
    code_str = str(code) if code is not None else None
    low = (text or "").lower()

    if spec:
        ambiguous_log: str | None = None
        if code_str:
            _, entry = _lookup_code_entry(spec, code_str)
            if entry and entry.get("log"):
                if entry.get("ambiguous"):
                    ambiguous_log = entry["log"]
                else:
                    return entry["log"]
            elif spec.get("code_pattern") and re.fullmatch(spec["code_pattern"], code_str):
                for row in spec.get("text") or ():
                    if not row.get("only_without_code") and row.get("log") == "risk_control" and row["match"] in low:
                        return "risk_control"
                return spec.get("unknown_code_log_kind", "other")

        if canonical == "opencode-go" and status == 402:
            return "window_used_up"

        # If a code string wasn't exact-matched in codes (e.g. a compound Go marker), check text rules on marker too.
        if code_str and not ambiguous_log and canonical == "opencode-go":
            marker_low = code_str.lower()
            for row in spec.get("text") or ():
                if row["match"] in marker_low and row.get("log"):
                    return row["log"]

        if low:
            for row in spec.get("text") or ():
                if row.get("only_without_code") and code_str:
                    continue
                if row["match"] in low and row.get("log"):
                    return row["log"]

        if ambiguous_log:
            return ambiguous_log

    coarse_map = refusals["coarse_kinds"]
    if coarse and coarse in coarse_map:
        return coarse_map[coarse]
    if status in (401, 403):
        return "auth"
    if status == 402:
        return "window_used_up"
    if status == 429:
        if code_str:
            for pspec in refusals["providers"].values():
                _, entry = _lookup_code_entry(pspec, code_str)
                if entry and entry.get("log") == "window_used_up":
                    return "window_used_up"
        return "concurrency"
    return "other"


def _is_known_refusal_code(code: str | None, *, provider: str | None = None) -> bool:
    if not code:
        return False
    refusals = load_provider_data()["refusals"]
    if provider:
        _, spec = _refusal_spec(provider)
        if spec:
            _, entry = _lookup_code_entry(spec, code)
            if entry and (entry.get("log") or entry.get("proxy")):
                return True
    for spec in refusals["providers"].values():
        _, entry = _lookup_code_entry(spec, code)
        if entry and (entry.get("log") or entry.get("proxy")):
            return True
    return False


REFUSAL_RULES_VERSION = 1


def refusal_rules_fingerprint() -> str:
    """Stable digest of the unified refusal table and error-part admission version."""
    canonical = json.dumps(load_provider_data()["refusals"], sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return f"{REFUSAL_RULES_VERSION}:{digest}"


# @beacon[
#   id=allocator-providers@is_refusal_error,
#   slice_labels=opc-basic,opc-allocator,opc-provider-billing,
#   kind=ast,
#   comment=Single refusal-event filter backed by config/allocator-providers.json: excludes aborts/transport/invalid-output, admits refusal HTTP statuses and known typed provider refusal codes (including statusless WebSocket codes such as xAI spending-limit), and checks table text markers only when a status exists.,
# ]
def is_refusal_error(error_type, status, body, *, provider: str | None = None) -> bool:
    """Whether an OpenCode error part is a provider refusal according to the unified provider table."""
    refusals = load_provider_data()["refusals"]
    if error_type in refusals["non_refusal_error_types"]:
        return False
    code = extract_provider_code(body, provider=provider)
    known_code = _is_known_refusal_code(code, provider=provider)
    if error_type == "provider.internal":
        return known_code
    if status in refusals["refusal_statuses"]:
        return True
    if known_code:
        return True
    if status is None:
        return False
    low = (body or "").lower()
    if not low:
        return False
    for spec in refusals["providers"].values():
        for row in spec.get("text") or ():
            if row["match"] in low:
                return True
    return any(marker in low for marker in (refusals.get("generic_refusal_markers") or ()))


# @beacon[
#   id=allocator-providers@error_code_of,
#   slice_labels=opc-basic,opc-allocator,opc-provider-billing,
#   kind=ast,
#   comment=Reads a call's stored error_code from typed OpenCode error fields and the shared provider code extractor instead of regex-searching serialized error JSON.,
# ]
def error_code_of(error, *, provider: str | None = None) -> str | None:
    """Extract the stored error_code for an OpenCode call from structured fields and the provider table."""
    if not error:
        return None
    if not isinstance(error, dict):
        return str(error)[:120]
    for source in (error, error.get("data") if isinstance(error.get("data"), dict) else None):
        if source is None:
            continue
        direct = source.get("code")
        if direct is not None and not isinstance(direct, bool) and isinstance(direct, (str, int)):
            val = str(direct).strip()
            if val:
                return val
    response = error.get("response") if isinstance(error.get("response"), dict) else {}
    data = error.get("data") if isinstance(error.get("data"), dict) else {}
    body = response.get("body") if isinstance(response.get("body"), str) else data.get("responseBody")
    if isinstance(body, str) and body:
        extracted = extract_provider_code(body, provider=provider)
        if extracted:
            return extracted
    status = error.get("status") if isinstance(error.get("status"), int) else data.get("statusCode")
    if status == 429:
        return "429"
    return error.get("name") or error.get("type") or "provider error"


def login_failure_category(error) -> str | None:
    """Classify a passive OpenAI login failure using typed OpenCode error fields and the provider table."""
    if not isinstance(error, dict):
        return None
    kind, status = error.get("type"), error.get("status")
    if kind == "aborted":
        return "cancelled"
    if kind in ("provider.transport", "provider.timeout"):
        return "transport"
    response = error.get("response")
    body = response.get("body") if isinstance(response, dict) else None
    code = None
    if isinstance(body, str):
        try:
            envelope = json.loads(body)
        except (ValueError, RecursionError):
            envelope = None
        item = envelope.get("error", envelope) if isinstance(envelope, dict) else None
        raw_code = item.get("code") if isinstance(item, dict) else item
        code = str(raw_code) if isinstance(raw_code, (str, int)) and not isinstance(raw_code, bool) else None
    if kind in ("provider.chatgpt-limit", "provider.rate-limit", "provider.quota") or status in (402, 429):
        return "quota"
    _, spec = _refusal_spec("openai")
    _, entry = _lookup_code_entry(spec, code)
    if entry and entry.get("login_category"):
        return entry["login_category"]
    if status == 401:
        return "http_401"
    if status == 403:
        return "http_403"
    if kind == "provider.auth" and status is None:
        return "authorization_without_http"
    return None


def is_auth_error_code(provider: str, code: str | None) -> bool:
    """Whether a typed provider error code signals that re-authentication is needed."""
    _, spec = _refusal_spec(provider)
    _, entry = _lookup_code_entry(spec, code)
    return bool(entry and entry.get("auth_needed") is True)


# ---------------------------------------------------------------------------- declared model catalog & variant readers

# @beacon[
#   id=allocator-providers@model_entry,
#   slice_labels=opc-basic,opc-allocator,opc-provider-billing,
#   kind=ast,
#   comment=Exact lookup of one declared model entry in config/allocator-providers.json's models table by exact <provider>/<model> id, returning a copy carrying its maker family and declared integer window (when declared; never synthesized) or None for an unknown id; decides nothing and performs zero substring or prefix matching.,
# ]
def model_entry(model_id: str | None, *, path: str | Path | None = None) -> dict[str, Any] | None:
    """Return a copy of the declared catalog entry for exact `model_id`, or None when unknown."""
    data = load_provider_data(path)
    if not isinstance(model_id, str) or not model_id:
        return None
    entry = data["models"].get(model_id)
    return copy.deepcopy(entry) if isinstance(entry, dict) else None


def resolve_pool_group(table: list, model: str):
    """Resolve the pool group a model draws on: exact model ref first, then provider segment, then longest prefix."""
    clean = (model or "").split("#", 1)[0]
    provider = clean.split("/", 1)[0] + "/" if "/" in clean else ""
    for prefix, group in table:
        if prefix == clean:
            return group
    if provider:
        for prefix, group in table:
            if prefix == provider:
                return group
    return next((group for prefix, group in table if clean.startswith(prefix)), None)


def strip_model_variant(model_id: str | None) -> tuple[str, bool]:
    """Return (base_model_id, is_priority_tier) using the table's configured variant suffix."""
    text = str(model_id or "")
    suffix = load_provider_data()["model_variants"]["priority_suffix"]
    if suffix and text.endswith(suffix):
        return text[:-len(suffix)], True
    return text, False


def model_service_tier(model_id: str | None, *, service_tier: str | None = None) -> str | None:
    """Service tier from an explicit provider field first, else the table's priority variant suffix."""
    if service_tier:
        return service_tier
    _, is_priority = strip_model_variant(model_id)
    return "priority" if is_priority else None


def model_twin(ref: dict) -> dict | None:
    """Return the older twin model ref dict from config/allocator-providers.json model_twins, or None."""
    cfg = load_provider_data()["model_twins"]
    provider = ref.get("providerID")
    name = ref.get("id") or ""
    if provider not in cfg["providers"]:
        return None
    openrouter_prefix = cfg["openrouter_prefix"] if provider == "openrouter" else ""
    if openrouter_prefix and not name.startswith(openrouter_prefix):
        return None
    inner = name[len(openrouter_prefix):]
    base, is_priority = strip_model_variant(inner)
    suffix = load_provider_data()["model_variants"]["priority_suffix"] if is_priority else ""
    exact = cfg["exact"]
    if base in exact:
        return {**ref, "id": openrouter_prefix + exact[base] + suffix}
    prefix = cfg["prefix"]
    if not base.startswith(prefix):
        return None
    rest = base[len(prefix):]
    return {**ref, "id": openrouter_prefix + cfg["fallback_prefix"] + rest + suffix}


# @beacon[
#   id=allocator-providers@resolve_catalog_cost,
#   slice_labels=opc-allocator,opc-provider-billing,
#   kind=ast,
#   comment=Exact catalog[provider]["models"][model_id]["cost"] lookup by exact model_id only (no variant stripping, dated-family proxy, or Claude prefix loop); unpriced models return ({}, None).,
# ]
def resolve_catalog_cost(provider: str, model_id: str, catalog: dict) -> tuple[dict, str | None]:
    """Resolve one model's published cost entry from the catalog by exact model_id only."""
    catalog_models = catalog.get(provider, {}).get("models", {})
    cost = catalog_models.get(model_id, {}).get("cost") or {}
    if cost:
        return cost, None
    return {}, None


# ---------------------------------------------------------------------------- unified quota window normaliser

def _window_slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-") or "window"


# @beacon[
#   id=allocator-providers@normalize_window_identity,
#   slice_labels=opc-basic,opc-allocator,opc-provider-billing,opc-usage-store,
#   kind=ast,
#   comment=Single quota-window normaliser shared by oc_subscriptions, usage_db_quota, allocator_windows and oc_posture: derives canonical window id, kind, seconds, scope and model from structured fields (kind, seconds, scope, model, id) first, falling back to legacy labels only for old cached snapshots.,
# ]
def normalize_window_identity(provider: str, window: dict) -> dict:
    """Normalize one provider quota window's identity from structured fields first, legacy labels last."""
    raw_id = str(window.get("id") or "").strip()
    kind = str(window.get("kind") or "").strip()
    label = str(window.get("label") or "").strip()
    seconds = window.get("seconds")
    if not _number(seconds):
        seconds = window.get("limit_window_seconds")
    seconds = int(seconds) if _number(seconds) and seconds > 0 else None
    scope = str(window.get("scope") or "").strip() or None
    model = window.get("model")
    if isinstance(model, dict):
        model = model.get("display_name") or model.get("name") or model.get("id")
    model = str(model).strip() if isinstance(model, str) and model.strip() else None

    if provider == "claude":
        if kind in ("weekly_all", "seven_day") or (kind == "weekly" and scope != "model" and not model):
            return {"id": "weekly", "label": "weekly", "kind": "weekly", "seconds": 604800,
                    "scope": "account", "model": None, "scope_key": None}
        if kind == "five_hour" or kind == "rolling_5h":
            return {"id": "5h", "label": "five-hour", "kind": "rolling_5h", "seconds": 18000,
                    "scope": "account", "model": None, "scope_key": None}
        if kind == "weekly_scoped" or (kind == "weekly" and (scope == "model" or model)):
            if not model:
                if raw_id.startswith("weekly:") and len(raw_id) > 7:
                    model = raw_id.split(":", 1)[1]
                else:
                    model = re.sub(r"\s+weekly$", "", label or "scoped", flags=re.IGNORECASE).strip() or "scoped"
            slug = _window_slug(model)
            return {"id": f"weekly:{slug}", "label": label or f"{model} weekly", "kind": "weekly",
                    "seconds": 604800, "scope": "model", "model": model, "scope_key": slug}

    # Structured seconds / kind path (ChatGPT and every normalized provider window).
    if kind in ("weekly", "seven_day", "weekly_all") or seconds == 604800:
        if scope == "model" or model:
            name = model or (raw_id.split(":", 1)[1] if ":" in raw_id else label or "model")
            slug = _window_slug(name)
            return {"id": f"weekly:{slug}", "label": label or f"{name} weekly", "kind": "weekly",
                    "seconds": 604800, "scope": "model", "model": name, "scope_key": slug}
        return {"id": "weekly", "label": label or "weekly", "kind": "weekly", "seconds": 604800,
                "scope": scope or "account", "model": None, "scope_key": None}
    if kind in ("rolling_5h", "five_hour") or seconds == 18000:
        if scope == "model" or model:
            name = model or (raw_id.split(":", 1)[1] if ":" in raw_id else label or "model")
            slug = _window_slug(name)
            return {"id": f"5h:{slug}", "label": label or f"{name} five-hour", "kind": "rolling_5h",
                    "seconds": 18000, "scope": "model", "model": name, "scope_key": slug}
        return {"id": "5h", "label": label or "five-hour", "kind": "rolling_5h", "seconds": 18000,
                "scope": scope or "account", "model": None, "scope_key": None}
    if kind == "monthly":
        return {"id": raw_id or "monthly", "label": label or "monthly", "kind": "monthly",
                "seconds": seconds, "scope": scope or "account", "model": model,
                "scope_key": _window_slug(model) if model else None}
    if kind == "daily" or seconds == 86400:
        return {"id": raw_id or "daily", "label": label or "daily", "kind": "daily",
                "seconds": 86400, "scope": scope or "account", "model": model,
                "scope_key": _window_slug(model) if model else None}

    # Canonical id path (e.g. stored SQLite window ids: "weekly", "5h", "monthly", "weekly:fable").
    if raw_id:
        base, sep, suffix = raw_id.partition(":")
        if base == "weekly":
            return {"id": raw_id, "label": label or raw_id, "kind": "weekly", "seconds": 604800,
                    "scope": "model" if sep and suffix else (scope or "account"),
                    "model": model or (suffix if sep and suffix else None),
                    "scope_key": _window_slug(suffix) if sep and suffix else None}
        if base == "5h":
            return {"id": raw_id, "label": label or raw_id, "kind": "rolling_5h", "seconds": 18000,
                    "scope": "model" if sep and suffix else (scope or "account"),
                    "model": model or (suffix if sep and suffix else None),
                    "scope_key": _window_slug(suffix) if sep and suffix else None}
        if base == "monthly":
            return {"id": raw_id, "label": label or raw_id, "kind": "monthly", "seconds": None,
                    "scope": scope or "account", "model": model, "scope_key": None}

    # Legacy cached snapshot fallback (only when structured kind/seconds/id were absent).
    lower = label.lower()
    if provider == "chatgpt":
        if lower == "five-hour":
            return {"id": "5h", "label": label, "kind": "rolling_5h", "seconds": 18000,
                    "scope": "account", "model": None, "scope_key": None}
        if lower == "weekly":
            return {"id": "weekly", "label": label, "kind": "weekly", "seconds": 604800,
                    "scope": "account", "model": None, "scope_key": None}
        if lower.endswith(" weekly"):
            name = label[:-7].strip()
            slug = _window_slug(name)
            return {"id": f"weekly:{slug}", "label": label, "kind": "weekly", "seconds": 604800,
                    "scope": "model", "model": name, "scope_key": slug}
        if lower.endswith(" five-hour"):
            name = label[:-10].strip()
            slug = _window_slug(name)
            return {"id": f"5h:{slug}", "label": label, "kind": "rolling_5h", "seconds": 18000,
                    "scope": "model", "model": name, "scope_key": slug}

    fallback = _window_slug(raw_id or kind or label or "window")
    return {"id": fallback, "label": label or fallback, "kind": kind or "period", "seconds": seconds,
            "scope": scope or ("model" if model else "account"), "model": model,
            "scope_key": _window_slug(model) if model else None}


def window_period_hours(window_or_id) -> float | None:
    """Window period in hours from structured seconds/kind first, else canonical window id."""
    if isinstance(window_or_id, dict):
        for key in ("window_seconds", "seconds", "limit_window_seconds"):
            val = window_or_id.get(key)
            if _number(val) and val > 0:
                return float(val) / 3600.0
        for key in ("window_kind", "source_kind", "kind"):
            kind = str(window_or_id.get(key) or "").strip().lower()
            if kind in _WINDOW_KIND_HOURS:
                return _WINDOW_KIND_HOURS[kind]
        wid = str(window_or_id.get("window") or window_or_id.get("id") or "").strip().lower()
    else:
        wid = str(window_or_id or "").strip().lower()
    if not wid:
        return None
    base = wid.split(":", 1)[0]
    return _WINDOW_KIND_HOURS.get(base)


# @beacon[
#   id=allocator-providers@is_model_scoped_window,
#   slice_labels=opc-allocator,opc-allocator-agent,
#   kind=ast,
#   comment=Exclude supplemental model sublimits by their qualified identity or explicit scoped kind; primary account periods remain capacity even when scope metadata records the plan's model coverage.,
# ]
def is_model_scoped_window(window_or_id) -> bool:
    """Distinguish additional model sublimits from primary periods carrying model-coverage metadata."""
    model_scope = False
    if isinstance(window_or_id, dict):
        if window_or_id.get("window_kind") == "weekly_scoped" or window_or_id.get("kind") == "weekly_scoped":
            return True
        model_scope = window_or_id.get("window_scope") == "model" or window_or_id.get("scope") == "model"
        wid = str(window_or_id.get("window") or window_or_id.get("id") or "").strip().lower()
    else:
        wid = str(window_or_id or "").strip().lower()
    if not wid or wid.startswith("balance:"):
        return model_scope and not wid
    base, sep, suffix = wid.partition(":")
    if sep and suffix and base in ("weekly", "5h", "monthly", "daily"):
        return True
    primary = wid in ("weekly", "5h", "monthly", "daily") or re.fullmatch(r"window-\d+(?:-\d+)?", wid)
    return model_scope and not primary


def is_opus_scoped_window(window: dict) -> bool:
    """Whether a Claude quota window is a model-scoped Opus window, read from structured model fields first."""
    if not isinstance(window, dict):
        return False
    if window.get("kind") != "weekly_scoped" and window.get("scope") != "model":
        return False
    for field in ("model_id", "model"):
        val = window.get(field)
        if isinstance(val, str) and val.strip():
            tokens = re.split(r"[^a-z0-9]+", val.lower())
            if "opus" in tokens:
                return True
    meta = normalize_window_identity("claude", window)
    return "opus" in re.split(r"[^a-z0-9]+", meta.get("scope_key") or "")


# ---------------------------------------------------------------------------- unified Claude subscription reader

# @beacon[
#   id=allocator-providers@claude_subscription_tier,
#   slice_labels=opc-basic,opc-claude-seats,opc-provider-billing,
#   kind=ast,
#   comment=Single Claude CLI subscriptionType and API-key-auth reader backed by config/allocator-providers.json: reads the CLI's own short plan token (max/ultra, stripping optional 'claude ' prefix or '_<tier>' suffix) and typed apiKey/apiKeySource/authMethod fields without substring matching.,
# ]
def claude_subscription_tier(value) -> str | None:
    """Normalize Claude CLI's subscriptionType (auth status short value or initialize display name) to its short plan token."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if not text:
        return None
    if text.startswith("claude "):
        text = text[len("claude "):].strip()
    token = text.split("_", 1)[0].split(" ", 1)[0]
    plans = load_provider_data()["claude_subscription"]["max_plans"]
    return token if token in plans else None


def is_claude_max_plan(value) -> bool:
    """Whether a Claude subscriptionType names an enrolled Max/Ultra plan."""
    return claude_subscription_tier(value) is not None


def is_claude_api_key_auth(auth: dict) -> bool:
    """Whether Claude auth status facts show an API key (API billing) in play."""
    if not isinstance(auth, dict):
        return False
    if auth.get("apiKey"):
        return True
    source = auth.get("apiKeySource")
    if source not in (None, "", "none"):
        return True
    method = str(auth.get("authMethod") or "").strip().lower()
    return method in load_provider_data()["claude_subscription"]["api_key_auth_methods"]
