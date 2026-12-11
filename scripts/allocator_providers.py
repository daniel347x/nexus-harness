"""Provider policy as data: one versioned file, ``config/allocator-providers.json`` (``allocator-providers/1``).

The payload proxy, seat allocator, usage readers and usage database read every provider-policy value from this one
file — maker families, display names, model variants and twins, Claude subscription plan tokens, company-facing rules,
standing seat caps, peak-billing clocks, allocator defaults, usage conversions and the unified provider refusal table
(codes first, headers first, provider words only where a provider gives no code). None of those values is a constant in
a script: change policy by changing the file, and every reader follows on its next run.

This module uses only the Python standard library so both ``proxy/oc_payload_proxy.py`` and ``scripts/`` import it
directly without extra dependencies.
"""
from __future__ import annotations

from datetime import datetime
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DATA_PATH = Path(__file__).resolve().parent.parent / "config" / "allocator-providers.json"
AGENTS_DIR = Path(__file__).resolve().parent.parent / "agents" / "agent"
SCHEMA = "allocator-providers/1"
_METADATA = ("basis", "source")   # a conversion row's keys that are not conversions
_REQUIRED = (
    "schema", "seat_caps", "rules", "families", "family_display", "model_variants",
    "model_twins", "claude_subscription", "peak_clocks", "go_peak_models",
    "defaults", "conversions", "refusals",
)

_CODE_QUOTED_RE = re.compile(r'"code"\s*:\s*"([^"]+)"')
_CODE_NUMBER_RE = re.compile(r'"code"\s*:\s*"?(\d+)')
_BODY_FIELD_RE = {
    "code": re.compile(r'"code"\s*:\s*"([a-z0-9_.:-]+)"', re.I),
    "type": re.compile(r'"type"\s*:\s*"([a-z0-9_.:-]+)"', re.I),
}
_MODEL_LINE_RE = re.compile(r"^model:\s*(\S+)\s*$", re.M)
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

    caps = data["seat_caps"]
    if not isinstance(caps, dict) or not all(type(value) is int and value >= 0 for value in caps.values()):
        fail("seat_caps", "must be an object of pool group to a whole number of seats")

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

    defaults_block = data["defaults"]
    if not isinstance(defaults_block, dict) or not defaults_block:
        fail("defaults", "must be an object of name to number")
    for name, value in defaults_block.items():
        if not _number(value):
            fail(f"defaults.{name}", "must be a number")

    conversions = data["conversions"]
    if not isinstance(conversions, dict):
        fail("conversions", "must be an object of maker to its named conversions")
    for maker, row in conversions.items():
        where = f"conversions.{maker}"
        if not isinstance(row, dict):
            fail(where, "must be an object")
        values = {name: value for name, value in row.items() if name not in _METADATA}
        if not values:
            fail(where, "names no conversion (a name mapped to a number)")
        for name, value in values.items():
            if value is not None and not _number(value):
                fail(f"{where}.{name}", "must be a number, or null for an unfitted conversion")
        for key in _METADATA:
            if not isinstance(row.get(key), str) or not row[key]:
                fail(where, f"needs a {key} line: a conversion says what it rests on")

    refusals = data["refusals"]
    if not isinstance(refusals, dict):
        fail("refusals", "must be an object")
    for key in ("route_providers", "coarse_kinds", "providers"):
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


# @beacon[
#   id=allocator-providers@load_provider_data,
#   slice_labels=opc-allocator,opc-runtime-code,opc-provider-billing,
#   kind=ast,
#   comment=Reads and shape-checks the one provider-policy data file (currently startup-pinned config/allocator-providers.json, cached per process via lru_cache) with maker families display names model variants twins Claude subscription tokens rules seat caps peak clocks defaults conversions and the unified provider refusal table.,
# ]
@lru_cache(maxsize=8)
def load_provider_data(path: str | Path | None = None) -> dict:
    """The provider table from `path` (default ``config/allocator-providers.json``), validated, as plain JSON data."""
    source = Path(path) if path is not None else DATA_PATH
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ProviderDataError(f"{source}: no provider data file") from None
    except ValueError as exc:
        raise ProviderDataError(f"{source}: not JSON ({exc})") from None
    _validate(data, source)
    return data


def defaults() -> dict:
    """The allocator's data-owned defaults: daily reserves, the landing aim and the hard cap."""
    return dict(load_provider_data()["defaults"])


def conversion(maker: str, name: str) -> dict | None:
    """One documented usage conversion, with what it rests on: ``{"value", "basis", "source"}``, or None."""
    row = load_provider_data()["conversions"].get(maker) or {}
    if row.get(name) is None:
        return None
    return {"value": row[name], "basis": row["basis"], "source": row["source"]}


# ---------------------------------------------------------------------------- unified provider refusal table

# @beacon[
#   id=allocator-providers@route_providers,
#   slice_labels=opc-basic,opc-allocator,opc-provider-billing,
#   kind=ast,
#   comment=Reads refusals.route_providers from config/allocator-providers.json mapping proxy route names to stored provider ids.,
# ]
def route_providers() -> dict[str, str]:
    """Proxy route name → stored provider id."""
    return dict(load_provider_data()["refusals"]["route_providers"])


def route_provider(name: str | None) -> str | None:
    """Map a proxy route name to its canonical stored provider id (pass-through when already canonical)."""
    if name is None:
        return None
    return load_provider_data()["refusals"]["route_providers"].get(name, name)


def provider_route(provider: str | None) -> str | None:
    """Map a canonical stored provider id to its proxy route name, or None."""
    if provider is None:
        return None
    for route_name, stored in load_provider_data()["refusals"]["route_providers"].items():
        if stored == provider:
            return route_name
    return None


def _refusal_spec(provider: str | None) -> tuple[str | None, dict | None]:
    if not provider:
        return None, None
    refusals = load_provider_data()["refusals"]
    canonical = refusals["route_providers"].get(provider, provider)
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
#   slice_labels=opc-basic,opc-allocator,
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


# ---------------------------------------------------------------------------- unified model-family & variant readers

def model_family_known(model: str | None) -> str | None:
    """The model's maker family from config/allocator-providers.json, or None when unrecognized."""
    if not model or not isinstance(model, str):
        return None
    name = model.split("#", 1)[0].strip().lower()
    if not name:
        return None
    last = name.rsplit("/", 1)[-1]
    families = load_provider_data()["families"]
    for text in (last, name):
        for row in families:
            if any(key in text for key in row["keys"]):
                return row["family"]
    return None


# @beacon[
#   id=allocator-providers@model_family,
#   slice_labels=opc-basic,opc-allocator,opc-provider-billing,
#   kind=ast,
#   comment=Single model-family reader backed by config/allocator-providers.json: maps any model ref or id to its maker family (or None via model_family_known when not in the table).,
# ]
def model_family(model: str) -> str:
    """The model's maker family (claude, gpt, deepseek, glm, kimi, qwen, grok, gemini, ...), whatever route it takes."""
    known = model_family_known(model)
    if known is not None:
        return known
    name = model.split("#", 1)[0].lower()
    parts = name.split("/")
    return parts[-2] if len(parts) > 1 else parts[-1]


@lru_cache(maxsize=256)
def agent_model(agent: str, agents_dir: str | Path | None = None) -> str | None:
    """Read an agent file's declared model: line (or None when absent or no file exists)."""
    if not agent or not isinstance(agent, str):
        return None
    directory = Path(agents_dir) if agents_dir is not None else AGENTS_DIR
    path = directory / f"{agent}.md"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    front = text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        front = text[3:end] if end > 0 else text
    found = _MODEL_LINE_RE.search(front)
    return found.group(1).split("#", 1)[0] if found else None


def agent_model_family(agent: str | None, *, agents_dir: str | Path | None = None) -> str | None:
    """The maker family of an agent's declared model from agents/agent/<agent>.md, or None."""
    if not agent:
        return None
    model = agent_model(agent, agents_dir)
    return model_family_known(model) if model else None


def ignition_family(model_id: str | None) -> str | None:
    """The single display family name for a Conductor ignition stamp, or None when zero or multiple families match."""
    if not model_id or not isinstance(model_id, str):
        return None
    data = load_provider_data()
    display = data["family_display"]
    low = model_id.split("#", 1)[0].lower()
    hits = [
        display[row["family"]]
        for row in data["families"]
        if row["family"] in display and any(key in low for key in row["keys"])
    ]
    return hits[0] if len(hits) == 1 else None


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


def resolve_catalog_cost(provider: str, model_id: str, catalog: dict) -> tuple[dict, str | None]:
    """Resolve one model's published cost entry from the catalog: exact base, dated family proxy, or provider prefix."""
    base, _ = strip_model_variant(model_id)
    catalog_models = catalog.get(provider, {}).get("models", {})
    cost = catalog_models.get(base, {}).get("cost") or {}
    if cost:
        return cost, None
    if "-" in base and base.rsplit("-", 1)[-1].isdigit():
        family = base.rsplit("-", 1)[0]
        cost = catalog_models.get(family, {}).get("cost") or {}
        if cost:
            return cost, "; dated model uses its undated family as a proxy"
    if model_family_known(f"{provider}/{base}") == "claude":
        for name, item in catalog_models.items():
            if base.startswith(name):
                cost = item.get("cost") or {}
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


def window_conversion_spec(provider: str, raw: dict, data: dict | None = None) -> tuple[str, dict, float] | None:
    """Return (parent_kind, conversion_row, ratio) for a converted quota window, or None."""
    table = load_provider_data() if data is None else data
    conversions = table.get("conversions") or {}
    meta = normalize_window_identity(provider, raw)
    if provider == "kimi" and meta["kind"] == "rolling_5h":
        spec = conversions.get("kimi") or {}
        ratio = spec.get("five_hour_to_monthly")
        parent_kind = "monthly"
    elif provider == "claude" and meta["scope"] == "model" and meta.get("scope_key"):
        spec = conversions.get("claude") or {}
        ratio = spec.get(f"{meta['scope_key']}_to_weekly")
        parent_kind = "weekly"
    else:
        return None
    if not _number(ratio) or float(ratio) <= 0:
        return None
    return parent_kind, spec, float(ratio)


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
