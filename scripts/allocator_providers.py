"""Provider policy as data: one versioned file, ``config/allocator-providers.json`` (``allocator-providers/1``).

The seat allocator and the usage database read every provider-policy value from this one file — the maker families
with the aliases that match their real model spellings, the company-facing no-Chinese rule, the standing seat caps,
the peak-billing clocks and the models they double, the allocator's daily reserves and landing aim, and the usage
conversions with what each is based on. None of those values is a constant in a script: change policy by changing
the file, and every reader follows on its next run.

The data is plain JSON as returned (rows carry IANA timezone names, not tzinfo objects); a reader that needs a zone
resolves it. ``defaults()`` and ``conversion()`` are optional shorthands; the windows builder reads the whole
``load_provider_data()`` record and can accept an injected record for offline fixtures.

This module only loads and checks the file's shape: it holds no policy of its own and makes no other decision.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DATA_PATH = Path(__file__).resolve().parent.parent / "config" / "allocator-providers.json"
SCHEMA = "allocator-providers/1"
_METADATA = ("basis", "source")   # a conversion row's keys that are not conversions
_REQUIRED = ("schema", "seat_caps", "rules", "families", "peak_clocks", "go_peak_models", "defaults", "conversions")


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

    defaults = data["defaults"]
    if not isinstance(defaults, dict) or not defaults:
        fail("defaults", "must be an object of name to number")
    for name, value in defaults.items():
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


# @beacon[
#   id=allocator-providers@load_provider_data,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reads and shape-checks the one provider-policy data file with maker families rules seat caps peak days and hours billing multipliers allocator defaults and fitted or unfitted conversions; returns cached plain JSON and keeps policy values in the file.,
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
    """The allocator's default numbers (a day's Claude reserve points, OpenRouter dollars, the landing aim)."""
    return dict(load_provider_data()["defaults"])


def conversion(maker: str, name: str) -> dict | None:
    """One documented usage conversion, with what it rests on: ``{"value", "basis", "source"}``, or None."""
    row = load_provider_data()["conversions"].get(maker) or {}
    if row.get(name) is None:
        return None
    return {"value": row[name], "basis": row["basis"], "source": row["source"]}
