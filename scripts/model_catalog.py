"""The sole models, effort, Refine and Read-Aloud catalog for the whole harness.

`config/models.json` is the one source of truth: every Python, TypeScript and Manager App consumer reads this
module instead of keeping its own hardcoded list, so adding or changing one model, effort label or Neon effort
is a data edit with zero code edits. The catalog is stat-keyed and reloads in-process whenever the file changes,
so a resident picks up an edit without a restart.

Pure stdlib on purpose: this module is imported under bare `python3 -I` and from the Claude host, so it must not
import a third-party package, `tomllib` or the usage engine. A missing, unreadable, corrupt or schema-invalid
catalog raises `InvalidModelsConfig` (a `ValueError`); there is no fallback dictionary anywhere.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from types import MappingProxyType
from typing import Any

SCHEMA_ID = "models-catalog/1"
DEFAULT_PATH = Path(__file__).resolve().parents[1] / "config" / "models.json"
# The default path is a git-tracked regular file, never a live-retargeted symlink: resolving it once at import
# keeps the /mnt/e 9P path walk off every read while the stat key still reloads a live edit.
_DEFAULT_RAW = DEFAULT_PATH
_DEFAULT_RESOLVED = DEFAULT_PATH.resolve()
_ROOT_KEYS = (
    "schema", "efforts", "claude_max", "antigravity", "chatgpt_login",
    "gpt_readable_prose", "refine", "read_aloud",
)
_READ_ALOUD_DEFAULT_KEYS = (
    "voice_id", "voice_name", "model_id", "voice_settings", "chunk_chars", "playback_rate",
    "output_format", "continuity_chars", "cache_max_mb", "first_chunk_chars",
)
_CONTEXT_REFERENCE_KEYS = (
    "planning_reference", "first_checkpoint", "source", "preparation_fraction", "strong_landing_fraction",
)
_THINK_CLAMP_KINDS = ("substring", "family_or_prefix")
_cache: tuple[tuple[Path, int, int], MappingProxyType[str, Any], re.Pattern[str]] | None = None


class InvalidModelsConfig(ValueError):
    """The catalog is absent, unreadable, corrupt or does not conform to the models-catalog schema."""


def _fail(resolved: Path, message: str) -> None:
    raise InvalidModelsConfig(f"{resolved}: {message}")


def _is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_positive_int(value: Any) -> bool:
    return type(value) is int and value > 0


def _is_number(value: Any) -> bool:
    return type(value) in (int, float)


def _is_fraction(value: Any) -> bool:
    return type(value) in (int, float) and 0 < value <= 1


def _require_mapping(value: Any, where: str, resolved: Path) -> dict[str, Any]:
    if not isinstance(value, dict):
        _fail(resolved, f"{where} must be an object")
    return value


def _require_str(value: Any, where: str, resolved: Path) -> str:
    if not _is_nonempty_str(value):
        _fail(resolved, f"{where} must be a non-empty string")
    return value


def _require_positive_int(value: Any, where: str, resolved: Path) -> int:
    if not _is_positive_int(value):
        _fail(resolved, f"{where} must be a positive integer")
    return value


def _require_str_list(value: Any, where: str, resolved: Path, *, unique: bool = False) -> list[str]:
    if not isinstance(value, list) or not value:
        _fail(resolved, f"{where} must be a non-empty list")
    if not all(_is_nonempty_str(item) for item in value):
        _fail(resolved, f"{where} must contain only non-empty strings")
    if unique and len(set(value)) != len(value):
        _fail(resolved, f"{where} must not repeat entries")
    return value


def _validate_efforts(block: Any, resolved: Path) -> list[str]:
    efforts = _require_mapping(block, "efforts", resolved)
    canonical = _require_str_list(efforts.get("canonical"), "efforts.canonical", resolved, unique=True)
    labels = _require_mapping(efforts.get("labels"), "efforts.labels", resolved)
    if set(labels) != set(canonical):
        _fail(resolved, "efforts.labels must name every canonical effort and nothing else")
    for effort, label in labels.items():
        _require_str(label, f"efforts.labels[{effort!r}]", resolved)
    reminder = _require_mapping(efforts.get("costly_reminder"), "efforts.costly_reminder", resolved)
    if not set(reminder) <= set(canonical):
        _fail(resolved, "efforts.costly_reminder may only name canonical efforts")
    for effort, text in reminder.items():
        _require_str(text, f"efforts.costly_reminder[{effort!r}]", resolved)
    variants = _require_str_list(efforts.get("manager_quick_variants"), "efforts.manager_quick_variants",
                                 resolved, unique=True)
    if not set(variants) <= set(canonical):
        _fail(resolved, "efforts.manager_quick_variants may only name canonical efforts")
    return canonical


def _validate_choice(value: Any, canonical: list[str], where: str, resolved: Path) -> None:
    choice = _require_mapping(value, where, resolved)
    _require_str(choice.get("model"), f"{where}.model", resolved)
    if choice.get("effort") not in canonical:
        _fail(resolved, f"{where}.effort must be a canonical effort")


def _validate_labelled_list(value: Any, where: str, resolved: Path) -> None:
    if not isinstance(value, list) or not value:
        _fail(resolved, f"{where} must be a non-empty list")
    for index, item in enumerate(value):
        entry = _require_mapping(item, f"{where}[{index}]", resolved)
        _require_str(entry.get("id"), f"{where}[{index}].id", resolved)
        _require_str(entry.get("label"), f"{where}[{index}].label", resolved)


def _validate_claude_max(block: Any, canonical: list[str], resolved: Path) -> re.Pattern[str]:
    claude = _require_mapping(block, "claude_max", resolved)
    _require_str_list(claude.get("families"), "claude_max.families", resolved, unique=True)
    pattern_text = _require_str(claude.get("id_pattern"), "claude_max.id_pattern", resolved)
    try:
        pattern = re.compile(pattern_text)
    except re.error as error:
        _fail(resolved, f"claude_max.id_pattern is not a valid regular expression: {error}")
    _validate_choice(claude.get("launch_default"), canonical, "claude_max.launch_default", resolved)
    _validate_labelled_list(claude.get("launch_suggestions"), "claude_max.launch_suggestions", resolved)
    note_writer = _require_mapping(claude.get("note_writer"), "claude_max.note_writer", resolved)
    _validate_choice(note_writer.get("default"), canonical, "claude_max.note_writer.default", resolved)
    _validate_labelled_list(note_writer.get("options"), "claude_max.note_writer.options", resolved)
    return pattern


def _validate_antigravity(block: Any, canonical: list[str], resolved: Path) -> None:
    antigravity = _require_mapping(block, "antigravity", resolved)
    models = _require_mapping(antigravity.get("models"), "antigravity.models", resolved)
    if not models:
        _fail(resolved, "antigravity.models must not be empty")
    for model_id, spec_value in models.items():
        where = f"antigravity.models[{model_id!r}]"
        spec = _require_mapping(spec_value, where, resolved)
        _require_str(spec.get("label"), f"{where}.label", resolved)
        _require_str(spec.get("family"), f"{where}.family", resolved)
        efforts = _require_str_list(spec.get("efforts"), f"{where}.efforts", resolved, unique=True)
        if not set(efforts) <= set(canonical):
            _fail(resolved, f"{where}.efforts may only name canonical efforts")
        transcript_format = _require_str(spec.get("transcript_model_format"), f"{where}.transcript_model_format",
                                          resolved)
        if "{model}" not in transcript_format or "{effort}" not in transcript_format:
            _fail(resolved, f"{where}.transcript_model_format must contain both '{{model}}' and '{{effort}}'")
        if type(spec.get("include_bare_transcript_model")) is not bool:
            _fail(resolved, f"{where}.include_bare_transcript_model must be a boolean")
        _require_str(spec.get("quota_note"), f"{where}.quota_note", resolved)
        reference = _require_mapping(spec.get("context_reference"), f"{where}.context_reference", resolved)
        if set(reference) != set(_CONTEXT_REFERENCE_KEYS):
            _fail(resolved, f"{where}.context_reference must carry exactly {sorted(_CONTEXT_REFERENCE_KEYS)}")
        _require_positive_int(reference.get("planning_reference"), f"{where}.context_reference.planning_reference",
                              resolved)
        _require_positive_int(reference.get("first_checkpoint"), f"{where}.context_reference.first_checkpoint",
                              resolved)
        _require_str(reference.get("source"), f"{where}.context_reference.source", resolved)
        for fraction_key in ("preparation_fraction", "strong_landing_fraction"):
            if not _is_fraction(reference.get(fraction_key)):
                _fail(resolved, f"{where}.context_reference.{fraction_key} must be a number in (0, 1]")
    launch = _require_mapping(antigravity.get("launch_default"), "antigravity.launch_default", resolved)
    model = _require_str(launch.get("model"), "antigravity.launch_default.model", resolved)
    if model not in models:
        _fail(resolved, "antigravity.launch_default.model must name one of antigravity.models")
    if launch.get("effort") not in models[model]["efforts"]:
        _fail(resolved, "antigravity.launch_default.effort must be one of that model's efforts")


def _validate_chatgpt_login(block: Any, resolved: Path) -> None:
    chatgpt = _require_mapping(block, "chatgpt_login", resolved)
    _require_str_list(chatgpt.get("public_models"), "chatgpt_login.public_models", resolved)


def _validate_gpt_readable_prose(block: Any, resolved: Path) -> None:
    prose = _require_mapping(block, "gpt_readable_prose", resolved)
    _require_str(prose.get("provider_id"), "gpt_readable_prose.provider_id", resolved)
    _require_str_list(prose.get("families"), "gpt_readable_prose.families", resolved)
    _require_str_list(prose.get("model_ids"), "gpt_readable_prose.model_ids", resolved)


def _validate_refine(block: Any, canonical: list[str], resolved: Path) -> set[str]:
    refine = _require_mapping(block, "refine", resolved)
    providers = _require_mapping(refine.get("providers"), "refine.providers", resolved)
    if not providers:
        _fail(resolved, "refine.providers must not be empty")
    for provider_id, provider_value in providers.items():
        where = f"refine.providers[{provider_id!r}]"
        provider = _require_mapping(provider_value, where, resolved)
        _require_str(provider.get("label"), f"{where}.label", resolved)
        _require_str(provider.get("default_model"), f"{where}.default_model", resolved)
        _require_str_list(provider.get("models"), f"{where}.models", resolved)
    default_provider = _require_str(refine.get("default_provider"), "refine.default_provider", resolved)
    if default_provider not in providers:
        _fail(resolved, "refine.default_provider must name one of refine.providers")
    policies = _require_mapping(refine.get("output_policies"), "refine.output_policies", resolved)
    default_policy = _require_mapping(policies.get("default"), "refine.output_policies.default", resolved)
    default_tokens = _require_positive_int(default_policy.get("default_tokens"),
                                           "refine.output_policies.default.default_tokens", resolved)
    max_tokens = _require_positive_int(default_policy.get("max_tokens"),
                                       "refine.output_policies.default.max_tokens", resolved)
    if default_tokens > max_tokens:
        _fail(resolved, "refine.output_policies.default.default_tokens must not exceed max_tokens")
    overrides = policies.get("overrides")
    if not isinstance(overrides, list):
        _fail(resolved, "refine.output_policies.overrides must be a list")
    for index, item in enumerate(overrides):
        where = f"refine.output_policies.overrides[{index}]"
        override = _require_mapping(item, where, resolved)
        if override.get("provider") not in providers:
            _fail(resolved, f"{where}.provider must name one of refine.providers")
        _require_str(override.get("model"), f"{where}.model", resolved)
        override_default = _require_positive_int(override.get("default_tokens"), f"{where}.default_tokens", resolved)
        override_max = _require_positive_int(override.get("max_tokens"), f"{where}.max_tokens", resolved)
        if override_default > override_max:
            _fail(resolved, f"{where}.default_tokens must not exceed max_tokens")
    clamps = refine.get("think_clamps")
    if not isinstance(clamps, list):
        _fail(resolved, "refine.think_clamps must be a list")
    for index, item in enumerate(clamps):
        where = f"refine.think_clamps[{index}]"
        clamp = _require_mapping(item, where, resolved)
        if clamp.get("match_kind") not in _THINK_CLAMP_KINDS:
            _fail(resolved, f"{where}.match_kind must be one of {list(_THINK_CLAMP_KINDS)}")
        _require_str_list(clamp.get("tokens"), f"{where}.tokens", resolved)
        for edge in ("from", "to"):
            if clamp.get(edge) not in canonical:
                _fail(resolved, f"{where}.{edge} must be a canonical effort")
    pricing = _require_mapping(refine.get("anthropic_display_pricing"),
                              "refine.anthropic_display_pricing", resolved)
    tiered = _require_mapping(pricing.get("tiered"), "refine.anthropic_display_pricing.tiered", resolved)
    for model_id, tier_value in tiered.items():
        where = f"refine.anthropic_display_pricing.tiered[{model_id!r}]"
        tier = _require_mapping(tier_value, where, resolved)
        _require_positive_int(tier.get("threshold_tokens"), f"{where}.threshold_tokens", resolved)
        for prices_key in ("base", "over"):
            prices = tier.get(prices_key)
            if not isinstance(prices, list) or len(prices) != 3 or not all(_is_number(price) for price in prices):
                _fail(resolved, f"{where}.{prices_key} must be a three-number list")
    exact = _require_mapping(pricing.get("exact"), "refine.anthropic_display_pricing.exact", resolved)
    for model_id, prices in exact.items():
        if not isinstance(prices, list) or len(prices) != 3 or not all(_is_number(price) for price in prices):
            _fail(resolved, f"refine.anthropic_display_pricing.exact[{model_id!r}] must be a three-number list")
    return set(providers)


def _validate_read_aloud(block: Any, canonical: list[str], providers: set[str], resolved: Path) -> None:
    read_aloud = _require_mapping(block, "read_aloud", resolved)
    rewrite_providers = _require_str_list(read_aloud.get("rewrite_providers"), "read_aloud.rewrite_providers",
                                          resolved)
    if not set(rewrite_providers) <= providers:
        _fail(resolved, "read_aloud.rewrite_providers may only name refine providers")
    rewrite_thinking = _require_str_list(read_aloud.get("rewrite_thinking"), "read_aloud.rewrite_thinking", resolved)
    if not set(rewrite_thinking) <= set(canonical):
        _fail(resolved, "read_aloud.rewrite_thinking may only name canonical efforts")
    defaults = _require_mapping(read_aloud.get("defaults"), "read_aloud.defaults", resolved)
    missing = [key for key in _READ_ALOUD_DEFAULT_KEYS if key not in defaults]
    if missing:
        _fail(resolved, f"read_aloud.defaults is missing required keys: {', '.join(missing)}")
    bitrate = _require_mapping(read_aloud.get("mp3_bitrate"), "read_aloud.mp3_bitrate", resolved)
    if not bitrate:
        _fail(resolved, "read_aloud.mp3_bitrate must not be empty")
    for name, value in bitrate.items():
        _require_positive_int(value, f"read_aloud.mp3_bitrate[{name!r}]", resolved)
    fallbacks = read_aloud.get("fallback_tts_models")
    if not isinstance(fallbacks, list) or not fallbacks:
        _fail(resolved, "read_aloud.fallback_tts_models must be a non-empty list")
    for index, item in enumerate(fallbacks):
        where = f"read_aloud.fallback_tts_models[{index}]"
        entry = _require_mapping(item, where, resolved)
        _require_str(entry.get("id"), f"{where}.id", resolved)
        _require_str(entry.get("name"), f"{where}.name", resolved)


def _read_json(resolved: Path) -> Any:
    try:
        raw = resolved.read_bytes()
    except OSError as error:
        raise InvalidModelsConfig(f"{resolved}: cannot read models catalog: {error}") from error
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise InvalidModelsConfig(f"{resolved}: models catalog is not UTF-8: {error}") from error
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise InvalidModelsConfig(f"{resolved}: models catalog is not valid JSON: {error}") from error


def _parse_and_validate(resolved: Path) -> tuple[dict[str, Any], re.Pattern[str]]:
    data = _read_json(resolved)
    if not isinstance(data, dict):
        _fail(resolved, "the models catalog must be a JSON object")
    if set(data) != set(_ROOT_KEYS):
        _fail(resolved, f"catalog keys must be exactly {list(_ROOT_KEYS)}, found {sorted(data)}")
    if data.get("schema") != SCHEMA_ID:
        _fail(resolved, f"schema must be {SCHEMA_ID!r}")
    canonical = _validate_efforts(data["efforts"], resolved)
    pattern = _validate_claude_max(data["claude_max"], canonical, resolved)
    _validate_antigravity(data["antigravity"], canonical, resolved)
    _validate_chatgpt_login(data["chatgpt_login"], resolved)
    _validate_gpt_readable_prose(data["gpt_readable_prose"], resolved)
    providers = _validate_refine(data["refine"], canonical, resolved)
    _validate_read_aloud(data["read_aloud"], canonical, providers, resolved)
    return data, pattern


def _freeze(value: Any) -> Any:
    """Deep-freeze a parsed catalog: dicts become read-only proxies and lists become tuples."""
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _thaw(value: Any) -> Any:
    """Deep-thaw a cached catalog: proxies become fresh dicts and tuples fresh lists."""
    if isinstance(value, MappingProxyType):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value


def _load_state(path: Path | None) -> tuple[MappingProxyType[str, Any], re.Pattern[str]]:
    """Read the catalog and its compiled id pattern, reloading when the stat key changes."""
    global _cache
    if path is None and Path(DEFAULT_PATH) == _DEFAULT_RAW:
        resolved = _DEFAULT_RESOLVED
    else:
        resolved = Path(path if path is not None else DEFAULT_PATH).resolve()
    try:
        stat = os.stat(resolved)
    except OSError as error:
        raise InvalidModelsConfig(f"{resolved}: cannot read models catalog: {error}") from error
    key = (resolved, stat.st_mtime_ns, stat.st_size)
    cached = _cache
    if cached is not None and cached[0] == key:
        return cached[1], cached[2]
    data, pattern = _parse_and_validate(resolved)
    catalog = _freeze(data)
    _cache = (key, catalog, pattern)
    return catalog, pattern


# @beacon[
#   id=model-catalog@load_catalog,
#   slice_labels=opc-agents-prompts,opc-basic,
#   kind=ast,
#   comment=Return the one immutable, schema-validated models catalog over the module's sole stat-keyed cache; the default path resolves once at import and then pays one os.stat per read, so a live models.json edit reloads in-process with no restart and a missing or invalid file raises InvalidModelsConfig instead of a fallback.,
# ]
def load_catalog(*, path: Path | None = None) -> MappingProxyType[str, Any]:
    """Return the validated catalog, reloading when the file's stat key changes."""
    return _load_state(path)[0]


def canonical_efforts(*, path: Path | None = None) -> tuple[str, ...]:
    """Return the canonical thinking-effort levels in catalog order."""
    return tuple(load_catalog(path=path)["efforts"]["canonical"])


def manager_quick_efforts(*, path: Path | None = None) -> tuple[str, ...]:
    """Return the effort levels offered for Manager quick launches."""
    return tuple(load_catalog(path=path)["efforts"]["manager_quick_variants"])


def claude_max_families(*, path: Path | None = None) -> tuple[str, ...]:
    """Return the Claude Max model families."""
    return tuple(load_catalog(path=path)["claude_max"]["families"])


def is_valid_claude_max_model(model: str, *, allow_family_alias: bool = False,
                              path: Path | None = None) -> bool:
    """Say whether a string is a Claude Max model id (or, optionally, a bare family alias)."""
    if not isinstance(model, str):
        return False
    catalog, pattern = _load_state(path)
    if pattern.fullmatch(model):
        return True
    return bool(allow_family_alias and model in catalog["claude_max"]["families"])


def claude_launch_descriptor(*, path: Path | None = None) -> dict[str, Any]:
    """Return a fresh Claude Max launch descriptor including the canonical efforts."""
    catalog = load_catalog(path=path)
    descriptor = _thaw(catalog["claude_max"])
    descriptor["efforts"] = list(catalog["efforts"]["canonical"])
    return descriptor


def antigravity_models(*, path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Return a fresh copy of the Antigravity model specs."""
    return _thaw(load_catalog(path=path)["antigravity"]["models"])


def antigravity_launch_descriptor(*, path: Path | None = None) -> dict[str, Any]:
    """Return a fresh Antigravity launch descriptor (launch default and model specs)."""
    return _thaw(load_catalog(path=path)["antigravity"])


# @beacon[
#   id=model-catalog@neon_transcript_models,
#   slice_labels=opc-agents-prompts,opc-neon-usage,
#   kind=ast,
#   comment=Expand every Antigravity model's transcript model ids from the one catalog: the bare id when its spec opts in plus the formatted id per declared effort, so a new Neon model or effort needs no Python edit.,
# ]
def neon_transcript_models(*, path: Path | None = None) -> frozenset[str]:
    """Return every transcript model id the Antigravity models can emit."""
    models = load_catalog(path=path)["antigravity"]["models"]
    names: set[str] = set()
    for model_id, spec in models.items():
        if spec["include_bare_transcript_model"]:
            names.add(model_id)
        for effort in spec["efforts"]:
            names.add(spec["transcript_model_format"].format(model=model_id, effort=effort))
    return frozenset(names)


def neon_context_reference(model: str = "gemini-4-neon", *, path: Path | None = None) -> dict[str, Any]:
    """Return a fresh copy of one model's context reference, or raise KeyError for an unknown model."""
    models = load_catalog(path=path)["antigravity"]["models"]
    if not isinstance(model, str) or model not in models:
        raise KeyError(model)
    return _thaw(models[model]["context_reference"])


def chatgpt_public_models(*, path: Path | None = None) -> frozenset[str]:
    """Return the ChatGPT model ids that may cross the passive login-evidence boundary."""
    return frozenset(load_catalog(path=path)["chatgpt_login"]["public_models"])


def gpt_readable_prose_match(*, path: Path | None = None) -> dict[str, Any]:
    """Return a fresh copy of the readable-prose provider and model match rules."""
    return _thaw(load_catalog(path=path)["gpt_readable_prose"])


def note_writer_descriptor(*, path: Path | None = None) -> dict[str, Any]:
    """Return a fresh note-writer descriptor with its defaults, options and valid efforts."""
    catalog = load_catalog(path=path)
    note_writer = _thaw(catalog["claude_max"]["note_writer"])
    return {
        "default": note_writer["default"],
        "options": note_writer["options"],
        "efforts": list(catalog["efforts"]["canonical"]),
        "id_pattern": catalog["claude_max"]["id_pattern"],
    }


def refine_descriptor(*, path: Path | None = None) -> dict[str, Any]:
    """Return a fresh copy of the Refine providers, policies, clamps and display pricing."""
    return _thaw(load_catalog(path=path)["refine"])


def read_aloud_descriptor(*, path: Path | None = None) -> dict[str, Any]:
    """Return a fresh copy of the Read-Aloud defaults, providers and voice models."""
    return _thaw(load_catalog(path=path)["read_aloud"])


# @beacon[
#   id=model-catalog@app_metadata_projection,
#   slice_labels=opc-agents-prompts,opc-pane,
#   kind=ast,
#   comment=Project the browser-consumed slices of the one catalog into a fresh JSON-serializable dict of exactly efforts, claude_max, antigravity, refine and read_aloud, so GET /api/app/metadata carries no model list of its own.,
# ]
def app_metadata_projection(*, path: Path | None = None) -> dict[str, Any]:
    """Return the five catalog slices the Manager App receives, as fresh plain data."""
    catalog = load_catalog(path=path)
    return {
        "efforts": _thaw(catalog["efforts"]),
        "claude_max": _thaw(catalog["claude_max"]),
        "antigravity": _thaw(catalog["antigravity"]),
        "refine": _thaw(catalog["refine"]),
        "read_aloud": _thaw(catalog["read_aloud"]),
    }
