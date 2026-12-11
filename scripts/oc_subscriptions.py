#!/usr/bin/env python3
"""Account registry and normalized readings for the built-in subscription providers.

The private ``~/.config/opencode-companion/subscriptions.json`` file contains labels,
settings and credential *references*, never credential values. Claude and ChatGPT
enrolment remains in its existing native registries. Provider HTTP, caching and
renewal stay in ``oc_usage.py``; this module owns accounts, adaptation and the small
``oc.sh subscriptions`` command. Set ``OC_SUBSCRIPTIONS`` to use another registry file.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import re
import signal
import stat
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent))

PROVIDERS = ("claude", "chatgpt", "kimi", "zai", "grok", "openrouter", "ollama", "opendesign", "opencode-go", "commandcode", "neon", "ledger")
LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
STATUSES = {"disabled", "auth_needed", "rate_limited", "refresh_triggered", "ok", "stale", "unavailable"}
RENEW_VALUES = {"auto", "deliberate", "never"}
REGISTRY_ENV = "OC_SUBSCRIPTIONS"
DEFAULT_REGISTRY = "~/.config/opencode-companion/subscriptions.json"
ACCOUNT_FIELDS = {"provider", "label", "enabled", "plan", "credentials", "settings"}
TOP_FIELDS = {"$schema", "schemaVersion", "accounts"}
SOURCE = {
    "claude": "api/oauth/usage · Claude Code login",
    "chatgpt": "wham/usage · Codex login (auto-refresh)",
    "kimi": "coding/v1/usages · OpenCode credential",
    "zai": "api/monitor/usage/quota/limit · OpenCode credential",
    "grok": "v1/billing · OpenCode credential",
    "openrouter": "api/v1/credits + api/v1/key · OpenCode credential",
    "ollama": "api/balance · OpenCode credential",
    "opendesign": "Open Design funding-check + billing summary · saved Vela control login",
    "opencode-go": "inference/go/v1/usage · OpenCode saved credential",
    "commandcode": "v1/billing/credits + v1/usage/summary · OpenCode saved credential",
    "neon": "native agy quota observations and separate pooled local estimate",
    "ledger": "usage ledger estimate · this machine's calls at list prices",
}
ALLOWED_PROVIDER_DATA = {
    "claude": {"opus_separate", "extra_usage", "frame_line", "needs_login", "account_stamp", "login",
               "credential_binding", "native_quota", "native_overage", "monthly",
               "reset_credits_observed_at", "reset_credits_age_seconds", "reset_credits_stale"},
    "chatgpt": {"plan_type", "limit_reached", "token_expires_at", "quota_state", "account_stamp"},
    "kimi": {"user_level_name", "windows_ratio", "legacy_window", "parallel_limit"},
    "zai": {"level", "limit_rows", "mcp_monthly"},
    "grok": {"product_usage", "unified_billing", "period_start", "period_end", "prepaid_balance_usd",
             "top_up_method", "token_expires_at"},
    "openrouter": {"keys", "credits_endpoint"},
    "ollama": {"allowance_usd", "purchased_usd", "period"},
    "opendesign": {"funding", "funding_check", "model_covered", "eligible", "reset_modes",
                    "wallet_total_usd", "wallet_period_start", "wallet_period_end"},
    "opencode-go": {"window_statuses"},
    "commandcode": {"window_statuses", "period_start", "period_end", "purchased_credits", "free_credits", "error_status"},
    "neon": {"measurement", "observation_state", "estimated", "account_identity", "expired_windows",
             "next_read_at", "last_attempt_at", "last_read_error", "manual_reading", "assumed_resets",
             "burn_per_hour", "totals", "calibration_source", "reset_sources", "errored_calls",
             "pending_future_calls", "pending_future_skew_limit_seconds", "pending_future_max_skew_seconds",
             "manual_reading_age_seconds", "manual_reading_stale", "native_invocations", "host_invocations",
             "plan_tiers", "cache_hits", "attribution", "observed_windows",
             "account_state", "validation_required", "validation_since", "validation_url",
             "signed_in", "projected", "projected_windows", "last_read_status",
             "last_skipped_at", "last_skip_reason", "saved_at_drain"},
    "ledger": {"opencode_providers", "spend_usd", "unpriced_calls", "unlimited_calls"},
}


class RegistryError(ValueError):
    """Bad registry input, account reference or switch mode."""


@dataclass(frozen=True)
class Account:
    provider: str
    label: str
    id: str
    enabled: bool
    plan: str | None
    credentials: tuple[dict, ...]
    settings: dict
    origin: str


@dataclass(frozen=True)
class ReadOptions:
    force: bool = False
    renew: str = "auto"


@dataclass
class Context:
    """One top-level call's clock and memoized secret-free native lookups."""

    now: float = field(default_factory=time.time)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)
    _integrations: list[dict] | None = field(default=None, init=False, repr=False, compare=False)
    _integrations_error: Exception | None = field(default=None, init=False, repr=False, compare=False)
    _integrations_read: bool = field(default=False, init=False, repr=False, compare=False)
    _selector: dict | None = field(default=None, init=False, repr=False, compare=False)
    _selector_error: Exception | None = field(default=None, init=False, repr=False, compare=False)
    _selector_read: bool = field(default=False, init=False, repr=False, compare=False)
    _claude_meter: Any = field(default=None, init=False, repr=False, compare=False)
    _chatgpt_registry: Any = field(default=None, init=False, repr=False, compare=False)
    _chatgpt_registry_error: Exception | None = field(default=None, init=False, repr=False, compare=False)
    _chatgpt_registry_read: bool = field(default=False, init=False, repr=False, compare=False)

    def integrations(self) -> list[dict]:
        """Read the public integration inventory once; never the secret credential route."""
        with self._lock:
            if self._integrations_read:
                if self._integrations_error is not None:
                    raise self._integrations_error
                return copy.deepcopy(self._integrations or [])
            self._integrations_read = True
            try:
                import oc_client
                value = oc_client.oc_get("/api/integration", timeout=10)
                if not isinstance(value, list):
                    raise RuntimeError("OpenCode returned an unexpected integration list")
                self._integrations = value
            except Exception as exc:  # noqa: BLE001 - callers expose only the exception type
                self._integrations_error = exc
                raise
            return copy.deepcopy(self._integrations)

    def selected_account(self) -> dict:
        from claude_headless import accounts as native
        with self._lock:
            if self._selector_read:
                if self._selector_error is not None:
                    raise self._selector_error
                return dict(self._selector or {})
            self._selector_read = True
            try:
                self._selector = native.selected_account()
            except Exception as exc:  # noqa: BLE001
                self._selector_error = exc
                raise
            return dict(self._selector)

    def claude_meter(self):
        import oc_usage

        with self._lock:
            if self._claude_meter is None:
                self._claude_meter = oc_usage.ClaudeMeterRead()
            return self._claude_meter

    def chatgpt_registry(self) -> Any:
        import chatgpt_accounts
        with self._lock:
            if self._chatgpt_registry_read:
                if self._chatgpt_registry_error is not None:
                    raise self._chatgpt_registry_error
                return self._chatgpt_registry
            self._chatgpt_registry_read = True
            try:
                self._chatgpt_registry = chatgpt_accounts.load_registry()
            except Exception as exc:  # noqa: BLE001
                self._chatgpt_registry_error = exc
                raise
            return self._chatgpt_registry


@dataclass(frozen=True)
class Adapter:
    provider: str
    title: str
    credential_kind: str
    integration: str | None
    settings: dict
    legacy_key: str
    discover: Callable[[Context], list[Account]]
    active: Callable[[list[Account], Context], dict[str, bool | None]]
    read_raw: Callable[[Account, ReadOptions, Context], dict]
    normalize: Callable[[Account, dict, Context], dict]
    capabilities: Callable[[Account, dict | None], dict]
    renew: Callable[[Account, Context], dict] | None = None


@dataclass(frozen=True)
class Registry:
    accounts: list[Account]
    source: str
    path: str
    error: str | None
    warnings: list[str]


def registry_path(path: str | None = None) -> Path:
    return Path(path or os.environ.get(REGISTRY_ENV) or DEFAULT_REGISTRY).expanduser()


def _account_error(path: Path, index: int, account_id: str, field_name: str, detail: str) -> RegistryError:
    return RegistryError(f"{path}: account[{index}] ({account_id}) {field_name}: {detail}")


def _validate_file(path: Path) -> tuple[list[Account], bool]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [], False
    except UnicodeDecodeError:
        raise RegistryError(f"{path}: not UTF-8 text") from None
    except OSError as exc:
        raise RegistryError(f"{path}: cannot read registry ({type(exc).__name__})") from None
    try:
        raw = json.loads(text)
    except (TypeError, ValueError):
        raise RegistryError(f"{path}: invalid JSON") from None
    if not isinstance(raw, dict):
        raise RegistryError(f"{path}: top level must be an object")
    extra = sorted(set(raw) - TOP_FIELDS)
    if extra:
        raise RegistryError(f"{path}: unknown top-level field(s): {', '.join(extra)}")
    if "$schema" in raw and not isinstance(raw["$schema"], str):
        raise RegistryError(f"{path}: $schema must be a string")
    if type(raw.get("schemaVersion")) is not int or raw.get("schemaVersion") != 1:
        raise RegistryError(f"{path}: schemaVersion must be 1")
    rows = raw.get("accounts")
    if not isinstance(rows, list):
        raise RegistryError(f"{path}: accounts must be an array")

    result: list[Account] = []
    ids: set[str] = set()
    credential_owners: dict[str, str] = {}
    null_integrations: set[str] = set()
    for index, row in enumerate(rows):
        hint = f"#{index}"
        if not isinstance(row, dict):
            raise _account_error(path, index, hint, "account", "must be an object")
        provider = row.get("provider")
        label = row.get("label")
        account_id = f"{provider}:{label}" if isinstance(provider, str) and isinstance(label, str) else hint
        extra = sorted(set(row) - ACCOUNT_FIELDS)
        if extra:
            raise _account_error(path, index, account_id, "account", f"unknown field(s): {', '.join(extra)}")
        if provider not in PROVIDERS:
            raise _account_error(path, index, account_id, "provider",
                                 f"unknown provider {provider!r}; built-in: {', '.join(PROVIDERS)}")
        if not isinstance(label, str) or not LABEL_RE.fullmatch(label):
            raise _account_error(path, index, account_id, "label", "must match ^[a-z0-9][a-z0-9-]{0,31}$")
        if account_id in ids:
            raise _account_error(path, index, account_id, "id", "duplicate account id")
        ids.add(account_id)
        enabled = row.get("enabled", True)
        if type(enabled) is not bool:
            raise _account_error(path, index, account_id, "enabled", "must be boolean")
        plan = row.get("plan")
        if plan is not None and (not isinstance(plan, str) or len(plan) > 40):
            raise _account_error(path, index, account_id, "plan", "must be a string of at most 40 characters")
        adapter = ADAPTERS[provider]
        refs = row.get("credentials")
        if not isinstance(refs, list) or not refs:
            raise _account_error(path, index, account_id, "credentials", "must be a non-empty array")
        if adapter.credential_kind in ("enrolled", "ledger", "vela", "local") and len(refs) != 1:
            raise _account_error(path, index, account_id, "credentials",
                                 f"{adapter.credential_kind} accounts take exactly one reference")
        clean_refs = []
        for ref_index, ref in enumerate(refs):
            where = f"credentials[{ref_index}]"
            if not isinstance(ref, dict):
                raise _account_error(path, index, account_id, where, "must be an object")
            kind = ref.get("kind")
            if kind != adapter.credential_kind:
                raise _account_error(path, index, account_id, where + ".kind",
                                     f"{provider} allows only {adapter.credential_kind!r}")
            allowed = ({"kind"} if kind in ("enrolled", "ledger", "vela") else
                       {"kind", "id"} if kind == "local" else {"kind", "integration", "id", "name"})
            extra = sorted(set(ref) - allowed)
            if extra:
                raise _account_error(path, index, account_id, where, f"unknown field(s): {', '.join(extra)}")
            clean = dict(ref)
            if kind == "local":
                identity = ref.get("id")
                if identity is not None and (not isinstance(identity, str) or not identity.strip()):
                    raise _account_error(path, index, account_id, where + ".id", "must be public identity text or null")
                if provider == "neon" and label in ("host", "unattributed") and identity is not None:
                    raise _account_error(path, index, account_id, where + ".id", "that identifier names diagnostic evidence, not a login")
                clean["id"] = identity.strip().lower() if identity else None
                if identity:
                    key = f"{provider}:{clean['id']}"
                    if key in credential_owners:
                        raise _account_error(path, index, account_id, where + ".id", "identity is already enrolled")
                    credential_owners[key] = account_id
            if kind == "opencode":
                if ref.get("integration") != adapter.integration:
                    raise _account_error(path, index, account_id, where + ".integration",
                                         f"must be {adapter.integration!r}")
                credential_id = ref.get("id")
                if credential_id is not None and (not isinstance(credential_id, str) or not credential_id):
                    raise _account_error(path, index, account_id, where + ".id", "must be a non-empty string or null")
                name = ref.get("name")
                if name is not None and (not isinstance(name, str) or len(name) > 32):
                    raise _account_error(path, index, account_id, where + ".name",
                                         "must be a string of at most 32 characters")
                clean["id"] = credential_id
                if credential_id is None:
                    if adapter.integration in null_integrations:
                        raise _account_error(path, index, account_id, where + ".id",
                                             f"two null references for integration {adapter.integration}")
                    null_integrations.add(adapter.integration)
                else:
                    owner = credential_owners.get(credential_id)
                    if owner is not None and owner != account_id:
                        raise _account_error(path, index, account_id, where + ".id",
                                             f"credential is already used by {owner}")
                    credential_owners[credential_id] = account_id
            clean_refs.append(clean)
        settings = row.get("settings", {})
        if not isinstance(settings, dict):
            raise _account_error(path, index, account_id, "settings", "must be an object")
        extra = sorted(set(settings) - set(adapter.settings))
        if extra:
            raise _account_error(path, index, account_id, "settings", f"unknown setting(s): {', '.join(extra)}")
        if provider == "openrouter" and "warn_below_usd" in settings:
            value = settings["warn_below_usd"]
            if not _number(value) or value < 0:
                raise _account_error(path, index, account_id, "settings.warn_below_usd",
                                     "must be a number greater than or equal to 0")
        if provider == "kimi" and "region" in settings and settings["region"] not in ("global", "cn"):
            raise _account_error(path, index, account_id, "settings.region", "must be 'global' or 'cn'")
        if provider == "ledger":
            detail = _ledger_settings_error(settings)
            if detail:
                raise _account_error(path, index, account_id, "settings", detail)
        if provider == "neon" and settings.get("selected_at") is not None:
            value = settings["selected_at"]
            if not _number(value) or value <= 0:
                raise _account_error(path, index, account_id, "settings.selected_at", "must be a positive timestamp")
        result.append(Account(provider, label, account_id, enabled, plan, tuple(clean_refs),
                              {**adapter.settings, **settings}, "file"))
    return result, True


def _ledger_settings_error(settings: dict) -> str | None:
    """Validate ledger allowances and optional reset modes without changing legacy rolling windows."""
    providers = settings.get("providers")
    if not isinstance(providers, list) or not providers or not all(
            isinstance(p, str) and re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", p) for p in providers):
        return "providers must be a non-empty array of OpenCode provider ids"
    limits = settings.get("limits")
    if not isinstance(limits, dict) or not limits or not all(
            isinstance(k, str) and k and _number(v) and v > 0 for k, v in limits.items()):
        return "limits must map model ids (or '*') to list-price dollars per billing period, each greater than 0"
    windows = settings.get("windows")
    if not isinstance(windows, list) or not windows:
        return "windows must be a non-empty array"
    ids: set[str] = set()
    for row in windows:
        if not isinstance(row, dict) or set(row) - {"id", "label", "seconds", "anchor", "share", "reset"}:
            return "each window takes only id, label, seconds or anchor, share, and optional reset"
        window_id = row.get("id")
        if not isinstance(window_id, str) or not LABEL_RE.fullmatch(window_id) or window_id in ids:
            return "each window needs a unique id matching ^[a-z0-9][a-z0-9-]{0,31}$"
        ids.add(window_id)
        if "label" in row and (not isinstance(row["label"], str) or not 0 < len(row["label"]) <= 32):
            return f"window {window_id}: label must be a string of at most 32 characters"
        if not _number(row.get("share")) or not 0 < row["share"] <= 1:
            return f"window {window_id}: share must be greater than 0 and at most 1"
        if ("seconds" in row) == ("anchor" in row):
            return f"window {window_id}: give exactly one of seconds (rolling) or anchor (billing month)"
        if "seconds" in row and (type(row["seconds"]) is not int or row["seconds"] <= 0):
            return f"window {window_id}: seconds must be a positive integer"
        if "anchor" in row and (not isinstance(row["anchor"], str) or _epoch(row["anchor"]) is None):
            return f"window {window_id}: anchor must be an ISO date-time (the plan's purchase time)"
        if "reset" in row:
            if row["reset"] not in ("rolling", "first_use", "weekly_utc") or "seconds" not in row:
                return f"window {window_id}: reset must be rolling, first_use or weekly_utc on a seconds window"
            if row["reset"] == "weekly_utc" and row["seconds"] != 604800:
                return f"window {window_id}: weekly_utc requires seconds 604800"
    concurrency = settings.get("concurrency")
    if concurrency is not None and (type(concurrency) is not int or concurrency <= 0):
        return "concurrency must be a positive integer or null"
    return None


def _discover_claude(ctx: Context) -> list[Account]:
    from claude_headless import accounts as native
    return [Account("claude", label, f"claude:{label}", True, None, ({"kind": "enrolled"},), {}, "enrolled")
            for label in native.account_labels()]


def _discover_chatgpt(ctx: Context) -> list[Account]:
    registry = ctx.chatgpt_registry()
    if registry is None:
        return [Account("chatgpt", "default", "chatgpt:default", True, None,
                        ({"kind": "enrolled"},), {}, "enrolled")]
    return [Account("chatgpt", label, f"chatgpt:{label}", True, None,
                    ({"kind": "enrolled"},), {}, "enrolled") for label in registry]


def _discover_opencode(ctx: Context, provider: str) -> list[Account]:
    integration = ADAPTERS[provider].integration
    row = next((item for item in ctx.integrations()
                if isinstance(item, dict) and item.get("id") == integration), None)
    connections = (row or {}).get("connections")
    saved = any(isinstance(item, dict) and item.get("type") == "credential" and isinstance(item.get("id"), str)
                for item in connections or [])
    if not saved:
        return []
    return [Account(provider, "default", f"{provider}:default", True, None,
                    ({"kind": "opencode", "integration": integration, "id": None},),
                    dict(ADAPTERS[provider].settings), "discovered")]


# @beacon[
#   id=oc-subscriptions@discover_neon,
#   slice_labels=opc-basic,opc-neon-usage,
#   kind=ast,
#   comment=Discover persisted Neon native_verified or legacy operator-declared account observations through the existing registry merge; listing never reads live quota, explicit identity bindings suppress duplicate aliases, and legacy unattributed entries are omitted once any enrolled or native_verified account exists.,
# ]
def _discover_neon(ctx: Context) -> list[Account]:
    """Discover only persisted public identities; listing accounts never invokes native quota."""
    import oc_usage_neon as neon
    rows = [Account("neon", "host", "neon:host", True, None, ({"kind": "local", "id": None},), {}, "discovered")]
    enrolled_by_id: dict[str, str] = {}
    has_enrolled = False
    try:
        file_rows, _ = _validate_file(registry_path())
        for item in file_rows:
            if item.provider == "neon":
                if item.enabled and item.label not in ("host", "unattributed"):
                    has_enrolled = True
                if item.credentials:
                    hashed = neon.identity_hash((item.credentials[0] or {}).get("id"))
                    if hashed:
                        enrolled_by_id[hashed] = item.label
    except RegistryError:
        pass
    accounts_map = neon.native_state().get("accounts") or {}
    has_verified = any(
        isinstance(entry, dict) and (entry.get("attribution") or {}).get("kind") == "native_verified"
        for entry in accounts_map.values()
    )
    for identity, reading in accounts_map.items():
        if not isinstance(reading, dict):
            continue
        attribution = reading.get("attribution") or {}
        kind = attribution.get("kind")
        hashed_key = neon.identity_hash(reading.get("identity") or attribution.get("identity") or identity)
        raw_label = enrolled_by_id.get(hashed_key) if hashed_key else None
        if not raw_label:
            raw_label = attribution.get("label") or reading.get("label")
        if (hashed_key and hashed_key in enrolled_by_id) or (
                kind in ("native_verified", "operator_declared") and isinstance(raw_label, str) and raw_label):
            label = str(raw_label).removeprefix("neon:")
        elif identity == "unattributed":
            if has_enrolled or has_verified:
                continue
            label = "unattributed"
        else:
            label = "login-" + hashlib.sha256(identity.encode()).hexdigest()[:10]
        if label == "host":
            continue
        rows.append(Account("neon", label, f"neon:{label}", True, reading.get("plan"),
                            ({"kind": "local", "id": reading.get("identity") or attribution.get("identity") or (None if identity == "unattributed" else identity)},),
                            {"selected_at": None}, "discovered"))
    return rows


def _active_neon(rows: list[Account], ctx: Context) -> dict[str, bool | None]:
    """Match Neon accounts against antigravity.login_account() by immutable identity, falling back to declaration only when unknown."""
    import oc_usage_neon as neon
    current_id, current_label, _ = neon._login_account_parts(neon._login_account())
    if current_id is not None:
        result: dict[str, bool | None] = {}
        for account in rows:
            if account.label in ("host", "unattributed"):
                result[account.id] = None
                continue
            cred_id = (account.credentials[0] or {}).get("id") if account.credentials else None
            acct_id = neon.identity_hash(cred_id) if cred_id else None
            if acct_id is not None:
                result[account.id] = acct_id == current_id
            else:
                result[account.id] = False if current_label != account.label else None
        return result
    decl = neon_declaration()
    return {a.id: (None if a.label in ("host", "unattributed") else
                   a.label == decl.get("label") if decl else None) for a in rows}


def _merge(file_accounts: list[Account], path: Path, source: str, error: str | None,
           warnings: list[str], ctx: Context) -> Registry:
    merged: list[Account] = []
    notes = list(warnings)
    for provider in PROVIDERS:
        entries = [a for a in file_accounts if a.provider == provider]
        adapter = ADAPTERS[provider]
        if adapter.credential_kind == "opencode" and entries:
            merged.extend(entries)
            continue
        try:
            discovered = adapter.discover(ctx)
        except Exception as exc:  # noqa: BLE001 - one broken compatibility source does not hide other accounts
            notes.append(f"{provider} compatibility discovery unavailable ({type(exc).__name__})")
            discovered = []
        if adapter.credential_kind == "opencode":
            merged.extend(discovered)
            continue
        merged.extend(entries)
        mentioned = {a.label for a in entries}
        identities = {ref.get("id") for a in entries for ref in a.credentials if ref.get("kind") == "local" and ref.get("id")}
        merged.extend(a for a in discovered if a.label not in mentioned and not
                      any(ref.get("kind") == "local" and ref.get("id") in identities for ref in a.credentials))
    return Registry(merged, source, str(path), error, notes)


def _current_registry(path: str | None = None, ctx: Context | None = None) -> Registry:
    where = registry_path(path)
    ctx = ctx or Context()
    try:
        file_accounts, exists = _validate_file(where)
    except RegistryError as exc:
        return _merge([], where, "compat", str(exc), [], ctx)
    return _merge(file_accounts, where, "file" if exists else "compat", None, [], ctx)


# @beacon[
#   id=oc-subscriptions@load,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Load and loudly validate the private registry, then merge native enrolment and implicit discovered accounts without writing or migrating them.,
# ]
def load(path: str | None = None) -> Registry:
    """Load one registry; malformed input raises RegistryError, a missing file is legal."""
    where = registry_path(path)
    file_accounts, exists = _validate_file(where)
    return _merge(file_accounts, where, "file" if exists else "compat", None, [], Context())


def _resolve_account(registry: Registry, ref: str) -> Account:
    if not isinstance(ref, str) or not ref:
        raise RegistryError("account reference must be provider:label (or a bare Claude label)")
    provider, label = (ref.split(":", 1) if ":" in ref else ("claude", ref))
    if provider not in ADAPTERS:
        raise RegistryError(f"unknown provider {provider!r}; built-in: {', '.join(PROVIDERS)}")
    account_id = f"{provider}:{label}"
    found = next((a for a in registry.accounts if a.id == account_id), None)
    if found is None:
        raise RegistryError(f"unknown subscription account {account_id}")
    return found


# @beacon[
#   id=oc-subscriptions@accounts,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Return registry accounts in fixed provider/file/enrolment order; a malformed file falls back to the compatibility set instead of stopping readings.,
# ]
def accounts(provider: str | None = None, *, include_disabled: bool = True) -> list[Account]:
    if provider is not None and provider not in ADAPTERS:
        raise RegistryError(f"unknown provider {provider!r}; built-in: {', '.join(PROVIDERS)}")
    return [a for a in _current_registry().accounts
            if (provider is None or a.provider == provider) and (include_disabled or a.enabled)]


def account(ref: str) -> Account:
    return _resolve_account(_current_registry(), ref)


def _active_claude(rows: list[Account], ctx: Context) -> dict[str, bool | None]:
    try:
        selected = ctx.selected_account().get("label")
    except Exception:  # noqa: BLE001
        selected = None
    return {a.id: (None if selected is None else a.label == selected) for a in rows}


def _active_chatgpt(rows: list[Account], ctx: Context) -> dict[str, bool | None]:
    try:
        registry = ctx.chatgpt_registry()
        integrations = ctx.integrations()
        native = next((i for i in integrations if isinstance(i, dict) and i.get("id") == "openai"), None)
        connections = (native or {}).get("connections") or []
        first = connections[0] if connections else {}
        active_id = first.get("id") if isinstance(first, dict) and first.get("type") == "credential" else None
    except Exception:  # noqa: BLE001
        return {a.id: None for a in rows}
    answer = {}
    for account_row in rows:
        enrolled = (registry or {}).get(account_row.label)
        credential_id = enrolled.credential_id if enrolled is not None else None
        answer[account_row.id] = (None if active_id is None or credential_id is None else credential_id == active_id)
    return answer


def _active_opencode(rows: list[Account], ctx: Context, provider: str) -> dict[str, bool | None]:
    integration = ADAPTERS[provider].integration
    try:
        native = next((i for i in ctx.integrations()
                       if isinstance(i, dict) and i.get("id") == integration), None)
        connections = (native or {}).get("connections") or []
        first = connections[0] if connections else {}
        active_id = first.get("id") if isinstance(first, dict) and first.get("type") == "credential" else None
    except Exception:  # noqa: BLE001
        active_id = None
        integrations_failed = True
    else:
        integrations_failed = False
    answer = {}
    for account_row in rows:
        credential_id = account_row.credentials[0].get("id")
        if credential_id is None:
            answer[account_row.id] = True
        elif integrations_failed:
            answer[account_row.id] = None
        else:
            answer[account_row.id] = credential_id == active_id
    return answer


def _status_from_registry(registry: Registry, ref: str | None, ctx: Context) -> list[dict]:
    rows = ([_resolve_account(registry, ref)] if ref is not None else list(registry.accounts))
    active: dict[str, bool | None] = {}
    for provider in PROVIDERS:
        group = [a for a in rows if a.provider == provider]
        if not group:
            continue
        try:
            active.update(ADAPTERS[provider].active(group, ctx))
        except Exception:  # noqa: BLE001
            active.update({a.id: None for a in group})
    result = []
    for item in rows:
        adapter = ADAPTERS[item.provider]
        result.append({
            "id": item.id, "provider": item.provider, "label": item.label, "title": adapter.title,
            "enabled": item.enabled, "plan": item.plan, "origin": item.origin,
            "active": active.get(item.id),
            "credentials": [{"kind": ref.get("kind"), "integration": ref.get("integration"),
                             "id": ref.get("id"), "name": ref.get("name")} for ref in item.credentials],
            "capabilities": adapter.capabilities(item, None),
        })
    return result


# @beacon[
#   id=oc-subscriptions@status,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=List cheap account status and capabilities with tri-state active bindings; performs no provider quota read.,
# ]
def status(ref: str | None = None) -> list[dict]:
    return _status_from_registry(_current_registry(), ref, Context())


def _slug(value: Any) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(value or "main").lower()).strip("-")
    return (slug or "main")[:32].strip("-") or "main"


def _unreferenced_credentials(registry: Registry, ctx: Context) -> list[dict]:
    try:
        integrations = ctx.integrations()
    except Exception:  # noqa: BLE001
        return []
    result = []
    for provider in PROVIDERS:
        adapter = ADAPTERS[provider]
        if adapter.credential_kind != "opencode":
            continue
        native = next((i for i in integrations if isinstance(i, dict) and i.get("id") == adapter.integration), None)
        connections = (native or {}).get("connections") or []
        saved = [c for c in connections if isinstance(c, dict) and c.get("type") == "credential"
                 and isinstance(c.get("id"), str)]
        referenced = {ref.get("id") for a in registry.accounts if a.provider == provider
                      for ref in a.credentials if ref.get("id") is not None}
        if any(ref.get("id") is None for a in registry.accounts if a.provider == provider for ref in a.credentials):
            first = connections[0] if connections else {}
            if isinstance(first, dict) and first.get("type") == "credential" and first.get("id"):
                referenced.add(first["id"])
        used_labels = {a.label for a in registry.accounts if a.provider == provider}
        for credential in saved:
            if credential["id"] in referenced:
                continue
            base = _slug(credential.get("label"))
            label, suffix = base, 2
            while label in used_labels:
                stem = base[:32 - len(str(suffix)) - 1].rstrip("-") or "main"
                label = f"{stem}-{suffix}"
                suffix += 1
            used_labels.add(label)
            entry = {"provider": provider, "label": label,
                     "credentials": [{"kind": "opencode", "integration": adapter.integration,
                                      "id": credential["id"]}]}
            result.append({"provider": provider, "integration": adapter.integration,
                           "id": credential["id"], "label": credential.get("label"),
                           "entry": json.dumps(entry, ensure_ascii=False, separators=(",", ":"))})
    return result


def unreferenced_credentials() -> list[dict]:
    return _unreferenced_credentials(_current_registry(), Context())


# @beacon[
#   id=oc-subscriptions@billing_account,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Map a saved credential to its registered billing account using ChatGPT enrolment or exact and follow-active OpenCode references before legacy provider-wide ledgers; real Go references therefore keep their account label without an active-selector guess or credential-value read.,
# ]
def billing_account(integration: str, credential_id: str, path: str | None = None) -> str | None:
    """The registry account ID (``chatgpt:personal``, ``grok:main``, ``ledger:go`` …) that a credential bills.

    Used by the usage database to label the credential the billing-identity hook saw active at a request.
    Reads the private registries only, never OpenCode or a credential value; a malformed registry raises
    (RegistryError, or chatgpt_accounts.RegistryError) so the caller leaves the call unattributed, not guessed.
    """
    if integration == "openai":
        import chatgpt_accounts
        label = next((a.label for a in (chatgpt_accounts.load_registry() or {}).values()
                      if a.credential_id == credential_id), None)
        return f"chatgpt:{label}" if label else None
    file_accounts, _ = _validate_file(registry_path(path))
    routed = [a for a in file_accounts if ADAPTERS[a.provider].credential_kind == "opencode"
              and ADAPTERS[a.provider].integration == integration]
    exact = next((a for a in routed if any(ref.get("id") == credential_id for ref in a.credentials)), None)
    if exact is not None:
        return exact.id
    following = [a for a in routed if any(ref.get("id") is None for ref in a.credentials)]
    if len(following) == 1:
        return following[0].id
    # A plan without a reader (Command Code) can use one provider-wide ledger account.
    ledgers = [a for a in file_accounts if a.provider == "ledger" and integration in (a.settings.get("providers") or [])]
    return ledgers[0].id if not routed and len(ledgers) == 1 else None


def _number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _num(value: Any) -> int | float | None:
    return value if _number(value) else None


def _bool(value: Any) -> bool | None:
    return value if type(value) is bool else None


def _epoch(value: Any) -> float | None:
    if _number(value):
        return float(value)
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError, OverflowError):
        return None


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    text = re.sub(r"(?i)\bBearer\s+[^\s,;]+", "Bearer <redacted>", text)
    text = re.sub(r"(?i)\b(access[_ -]?token|refresh[_ -]?token|api[_ -]?key)=([^\s,;]+)", r"\1=<redacted>", text)
    text = re.sub(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "<email>", text)
    text = re.sub(r"(?<![A-Za-z0-9:/?])(?:[A-Za-z]:\\[^\s;'\"<>|]+|~/[^\s;'\"<>|]+|/[^\s;'\"<>|]+)", "<path>", text)
    return text


def _normalize_window(row: Any) -> dict | None:
    """Project one window, retaining numeric scoped shares in their parent weekly units."""
    if not isinstance(row, dict):
        return None
    label = _clean_text(row.get("label") or row.get("id") or "window") or "window"
    kind = row.get("kind") if row.get("kind") in {"rolling_5h", "daily", "weekly", "monthly", "period"} else "period"
    unit = row.get("unit") if row.get("unit") in {"percent", "credits", "usd", "requests", "tokens"} else "percent"
    used, limit, remaining = _num(row.get("used")), _num(row.get("limit")), _num(row.get("remaining"))
    percent = _num(row.get("percent_used"))
    if percent is None and unit == "percent":
        percent = used
    if percent is None and _number(used) and _number(limit) and limit:
        percent = used / limit * 100
    if percent is not None and not 0 <= percent <= 100:
        percent = None
        if unit == "percent":
            used = remaining = None
    if limit is None and unit == "percent":
        limit = 100
    if _number(percent):
        percent = round(percent, 2)
        if unit == "percent":
            used = percent
        if remaining is None and unit == "percent":
            remaining = round(100 - percent, 2)
    if remaining is None and _number(limit) and _number(used):
        remaining = limit - used
    scope = row.get("scope") if row.get("scope") in {"account", "model", "product", "key"} else "account"
    seconds = row.get("seconds") if type(row.get("seconds")) is int else None
    reset = _epoch(row.get("resets_at"))
    semantics = row.get("reset_semantics")
    if semantics not in {"timestamp", "rolling_after_consumption", "unknown"}:
        semantics = "timestamp" if reset is not None else "unknown"
    result = {"id": _clean_text(row.get("id") or _slug(label)) or "window", "label": label, "kind": kind,
              "seconds": seconds, "unit": unit, "used": used, "limit": limit, "remaining": remaining,
              "percent_used": percent, "percent_resolution": _num(row.get("percent_resolution")),
              "resets_at": reset, "reset_semantics": semantics, "scope": scope,
              "model": _clean_text(row.get("model")) if row.get("model") is not None else None}
    for key in ("allowance_percent_of_weekly", "used_percent_of_weekly"):
        if _num(row.get(key)) is not None:
            result[key] = _num(row[key])
    return result


def _normalize_balance(row: Any) -> dict | None:
    if not isinstance(row, dict):
        return None
    total, used, remaining = _num(row.get("total")), _num(row.get("used")), _num(row.get("remaining"))
    if remaining is None and _number(total) and _number(used):
        remaining = total - used
    warn = _num(row.get("warn_below"))
    low = _bool(row.get("low"))
    if low is None and _number(remaining) and _number(warn):
        low = remaining < warn
    period = row.get("period") if row.get("period") in {"lifetime", "monthly", "weekly", "daily"} else "lifetime"
    semantics = row.get("reset_semantics")
    if semantics not in {"never", "timestamp", "unknown"}:
        semantics = "never" if period == "lifetime" else "unknown"
    return {"id": _clean_text(row.get("id") or "credits") or "credits",
            "label": _clean_text(row.get("label") or row.get("id") or "credit") or "credit",
            "kind": row.get("kind") if row.get("kind") in {"prepaid", "spend_cap", "wallet", "key_limit"} else "prepaid",
            "scope": "key" if row.get("scope") == "key" else "account",
            "currency": _clean_text(row.get("currency")) if row.get("currency") is not None else None,
            "total": total, "used": used, "remaining": remaining, "period": period,
            "resets_at": _epoch(row.get("resets_at")), "reset_semantics": semantics,
            "enabled": _bool(row.get("enabled")), "warn_below": warn, "low": low}


def _normalize_banked(rows: Any) -> list[dict] | None:
    if rows is None:
        return None
    if not isinstance(rows, list):
        return None
    result = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        count = row.get("count", 1)
        result.append({"count": count if type(count) is int else 1,
                       "clears": [str(c) for c in row.get("clears") or [] if isinstance(c, str)],
                       "expires_at": _epoch(row.get("expires_at")), "granted_at": _epoch(row.get("granted_at")),
                       "title": _clean_text(row.get("title")) if row.get("title") is not None else None,
                       "usable_now": _bool(row.get("usable_now")), "paused": _bool(row.get("paused"))})
    return sorted(result, key=lambda r: r["expires_at"] if r["expires_at"] is not None else float("inf"))


# @beacon[
#   id=oc-subscriptions@static_capabilities,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Declare account coverage and selection semantics; Neon observations retain manual native selection while its separate pooled host reader alone covers unattributed calls.,
# ]
def _static_capabilities(provider: str, account: Account, raw: dict | None = None) -> dict:
    """Static reader coverage with only provider-supported dynamic account capabilities."""
    common = {"read_usage": True, "concurrency_limit": None}
    if provider == "neon":
        return {**common, "quota_kind": "windows", "renew": "none", "switch_modes": ["manual", "record"],
                "running_account_semantics": "unknown", "switch_spends_quota": False, "at_limit": "unknown",
                "model_families": ["antigravity/"] if account is None or account.label == "host" else []}
    if provider == "claude":
        extra = (raw or {}).get("extra_usage") if isinstance(raw, dict) else None
        enabled = isinstance(extra, dict) and extra.get("is_enabled") is True and extra.get("spend_limit_reached") is not True
        at_limit = ("unknown" if not isinstance(extra, dict) or
                    (isinstance(raw, dict) and raw.get("ok") is True and extra.get("is_enabled") is None)
                    else "extra_usage" if enabled else "stop")
        return {**common, "quota_kind": "both", "renew": "background", "switch_modes": ["new_work", "migrate"],
                "running_account_semantics": "keep_login", "switch_spends_quota": False,
                "at_limit": at_limit, "model_families": ["anthropic/"]}
    if provider == "chatgpt":
        return {**common, "quota_kind": "windows", "renew": "automatic", "switch_modes": ["activate"],
                "running_account_semantics": "follow_active", "switch_spends_quota": True,
                "at_limit": "stop", "model_families": ["openai/"]}
    if provider == "ledger":
        settings = account.settings if account is not None else {}
        concurrency = settings.get("concurrency")
        return {**common, "quota_kind": "windows", "renew": _wake_renew(provider), "switch_modes": [],
                "running_account_semantics": "unknown", "switch_spends_quota": None, "at_limit": "stop",
                "concurrency_limit": concurrency if type(concurrency) is int else None,
                "model_families": [f"{name}/" for name in settings.get("providers") or []]}
    if provider == "ollama":
        balances = (raw or {}).get("balances") if isinstance(raw, dict) else None
        wallet = any(isinstance(row, dict) and row.get("enabled") is True for row in balances or [])
        return {**common, "quota_kind": "both", "renew": _wake_renew(provider), "switch_modes": [],
                "running_account_semantics": "unknown", "switch_spends_quota": None,
                "at_limit": "extra_usage" if wallet else "stop",
                "concurrency_limit": 10, "model_families": ["ollama-cloud/"]}
    if provider == "opendesign":
        balances = (raw or {}).get("balances") if isinstance(raw, dict) else []
        wallet = any(isinstance(row, dict) and row.get("enabled") is True for row in balances or [])
        return {**common, "quota_kind": "both", "renew": _wake_renew(provider), "switch_modes": [],
                "running_account_semantics": "unknown", "switch_spends_quota": None,
                "at_limit": "extra_usage" if wallet else "unknown",
                "concurrency_limit": 50, "model_families": ["opendesign/"]}
    families = {"kimi": "kimi-code-plan-global/", "zai": "zai-coding-plan/", "grok": "xai/",
                "openrouter": "openrouter/", "opencode-go": "opencode-go/", "commandcode": "commandcode/"}
    quota = "both" if provider == "kimi" else "balance" if provider == "openrouter" else "windows"
    at_limit = "unknown" if provider == "opencode-go" else "stop"
    if provider == "kimi" and isinstance(raw, dict):
        wallet = next((b for b in raw.get("balances") or [] if isinstance(b, dict) and b.get("id") == "wallet"), None)
        if wallet and wallet.get("enabled") is True:
            at_limit = "extra_usage"
    return {**common, "quota_kind": quota, "renew": _wake_renew(provider), "switch_modes": [],
            "running_account_semantics": "unknown", "switch_spends_quota": None,
            "at_limit": at_limit, "model_families": [families[provider]]}


def _wake_renew(provider: str) -> str:
    """``background`` for a provider whose module declares a meter wake (oc_usage_wake), else ``none``."""
    import oc_usage  # noqa: F401 - registers every provider module and its wake
    import oc_usage_wake
    return "background" if oc_usage_wake.hook(provider) else "none"


# @beacon[
#   id=oc-subscriptions@conform,
#   slice_labels=opc-basic,opc-neon-usage,opc-provider-billing,
#   kind=ast,
#   comment=Conform one provider reading to the normalized envelope, filling missing fields and dropping non-allowlisted provider data without inventing zero quota.,
# ]
def conform(reading: dict, account: Account, status_map: dict | None = None) -> dict:
    if not isinstance(reading, dict):
        raise TypeError("reading must be a dictionary")
    status_map = status_map or {}
    raw_status = reading.get("status")
    status = status_map.get(raw_status, raw_status)
    if status is None:
        if reading.get("rate_limited") is True:
            status = "rate_limited"
        elif reading.get("refresh_triggered") is True:
            status = "refresh_triggered"
        elif reading.get("ok") is True and not reading.get("stale"):
            status = "ok"
        elif reading.get("stale") is True:
            status = "stale"
        else:
            status = "unavailable"
    if status not in STATUSES:
        status = "unavailable"
    raw_account = reading.get("account") if isinstance(reading.get("account"), dict) else {}
    observed = _epoch(reading.get("observed_at"))
    age = _num(reading.get("age_seconds"))
    if age is None and observed is not None and _number(reading.get("_now")):
        age = max(0.0, reading["_now"] - observed)
    provider_data = reading.get("provider_data") if isinstance(reading.get("provider_data"), dict) else {}
    allowed = ALLOWED_PROVIDER_DATA[account.provider]
    models = reading.get("models") if isinstance(reading.get("models"), dict) else None
    clean_models = None if models is None else {
        str(name): {"available": _bool((value or {}).get("available")),
                    "available_at": _epoch((value or {}).get("available_at"))}
        for name, value in models.items() if isinstance(value, dict)}
    notes = [_clean_text(n) for n in reading.get("notes") or [] if isinstance(n, str)]
    if isinstance(reading.get("note"), str) and reading["note"] not in notes:
        notes.append(_clean_text(reading["note"]))
    stale = bool(reading.get("stale")) or status == "stale"
    if status in {"auth_needed", "rate_limited", "refresh_triggered"} and observed is not None:
        stale = True
    result = {
        "schemaVersion": 1, "id": account.id, "provider": account.provider,
        "account": {"label": account.label, "identity": raw_account.get("identity"),
                    "active": _bool(raw_account.get("active")),
                    "binding": _clean_text(raw_account.get("binding") or reading.get("binding") or "configured account"),
                    "plan": account.plan or reading.get("plan") or reading.get("plan_type"), "origin": account.origin},
        "ok": status == "ok", "status": status,
        "source": _clean_text(reading.get("source") or SOURCE[account.provider]) or SOURCE[account.provider],
        "observed_at": observed, "age_seconds": age, "stale": stale,
        "error": _clean_text(reading.get("error")), "retry_at": _epoch(reading.get("retry_at")),
        "windows": [w for w in (_normalize_window(row) for row in reading.get("windows") or []) if w],
        "balances": [b for b in (_normalize_balance(row) for row in reading.get("balances") or []) if b],
        "banked_resets": _normalize_banked(reading.get("banked_resets")), "models": clean_models,
        "capabilities": _static_capabilities(account.provider, account, reading),
        "provider_data": {k: copy.deepcopy(v) for k, v in provider_data.items() if k in allowed},
        "notes": [n for n in notes if n],
    }
    return result


def _expire_windows(reading: dict, now: float) -> None:
    observed = reading.get("observed_at")
    for window in reading["windows"]:
        reset = window.get("resets_at")
        if reset is not None and reset <= now and (observed is None or observed < reset):
            window.update(used=None, remaining=None, percent_used=None)


def _claude_window(row: Any) -> dict | None:
    """Keep each Claude allowance in its own points and preserve the reported parent shares."""
    if not isinstance(row, dict):
        return None
    from allocator_providers import normalize_window_identity
    kind = row.get("kind")
    meta = normalize_window_identity("claude", row)
    window_id = meta["id"]
    label = _clean_text(meta["label"]) or window_id
    normalized_kind = meta["kind"]
    seconds = meta["seconds"]
    scope = meta["scope"]
    model = meta["model"]
    percent = _num(row.get("percent"))
    result = {"id": window_id, "label": label, "kind": normalized_kind, "seconds": seconds, "unit": "percent",
              "used": percent, "limit": 100 if percent is not None else None,
              "remaining": round(100 - percent, 2) if percent is not None else None, "percent_used": percent,
              "percent_resolution": None, "resets_at": row.get("resets_at"),
              "reset_semantics": "timestamp" if _epoch(row.get("resets_at")) is not None else "unknown",
              "scope": scope, "model": model}
    if kind == "weekly_scoped":
        for key in ("allowance_percent_of_weekly", "used_percent_of_weekly"):
            if _num(row.get(key)) is not None:
                result[key] = _num(row[key])
    return result


def _minor(row: Any) -> float | None:
    if not isinstance(row, dict) or not _number(row.get("amount_minor")):
        return None
    exponent = row.get("exponent", row.get("decimal_places", 2))
    if not _number(exponent) or exponent < 0:
        return None
    return row["amount_minor"] / (10 ** exponent)


def _claude_balances(raw: dict) -> list[dict]:
    extra = raw.get("extra_usage") if isinstance(raw.get("extra_usage"), dict) else {}
    exponent = extra.get("decimal_places", 2)
    divisor = 10 ** exponent if _number(exponent) and exponent >= 0 else 100
    cap = extra.get("monthly_limit") / divisor if _number(extra.get("monthly_limit")) else None
    used = extra.get("used_credits") / divisor if _number(extra.get("used_credits")) else None
    remaining = extra.get("monthly_remaining") / divisor if _number(extra.get("monthly_remaining")) else None
    if remaining is None and cap is not None and used is not None:
        remaining = max(0, cap - used)
    rows = []
    if extra:
        rows.append({"id": "extra_usage", "label": "extra usage (monthly spend cap)", "kind": "spend_cap",
                     "scope": "account", "currency": extra.get("currency"), "total": cap, "used": used,
                     "remaining": remaining, "period": "monthly", "resets_at": None, "reset_semantics": "unknown",
                     "enabled": _bool(extra.get("is_enabled")), "warn_below": None, "low": None})
        prepaid = extra.get("prepaid_balance")
        if isinstance(prepaid, dict):
            rows.append({"id": "prepaid", "label": "prepaid balance", "kind": "prepaid", "scope": "account",
                         "currency": prepaid.get("currency"), "total": None, "used": None,
                         "remaining": _minor(prepaid), "period": "lifetime", "resets_at": None,
                         "reset_semantics": "unknown", "enabled": None, "warn_below": None, "low": None})
    return rows


# @beacon[
#   id=oc-subscriptions@normalize_claude,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Normalize the shared monthly-first Claude reading, including scoped shares and separate banked and spend data. An annual fallback retains its own generation clock and overage state; optional monthly history cannot become current balances or veto the meter.,
# ]
def normalize_claude(account: Account, raw: dict, ctx: Context) -> dict:
    """Normalize account-bound quota and sign-in facts without joining their different clocks."""
    transformed = dict(raw)
    not_enrolled = (raw.get("not_enrolled") is True
                    or raw.get("enrollment_status") == "not_enrolled"
                    or raw.get("status") == "not_enrolled")
    annual_fallback = isinstance(raw.get("monthly"), dict)
    if raw.get("status") == "disabled":
        status = "disabled"
    elif annual_fallback:
        status = "ok" if raw.get("ok") else "stale" if raw.get("stale") else "unavailable"
    elif (raw.get("needs_login") is True or not_enrolled or
          (raw.get("local_auth_error") is True and raw.get("needs_login") is not False)):
        status = "auth_needed"
    elif raw.get("rate_limited") is True:
        status = "rate_limited"
    elif raw.get("refresh_triggered") is True or raw.get("status") == "refresh_triggered":
        status = "refresh_triggered"
    elif raw.get("ok") is True and not raw.get("stale"):
        status = "ok"
    elif raw.get("stale") is True:
        status = "stale"
    else:
        status = "unavailable"
    error = raw.get("error")
    if status == "auth_needed" and error and not raw.get("login_hint_added"):
        command = (f"enroll {account.label} --email EMAIL" if not_enrolled and "login" not in raw
                   else f"login {account.label}")
        if f"oc.sh claude_accounts {command}" not in str(error):
            error = f"{error}; run oc.sh claude_accounts {command}"
    stamp = raw.get("account") if isinstance(raw.get("account"), dict) else {}
    extra = raw.get("extra_usage") if isinstance(raw.get("extra_usage"), dict) else {}
    transformed.update({
        "status": status, "error": error, "source": raw.get("source") or SOURCE["claude"],
        "account": {**stamp, "identity": None if annual_fallback else stamp.get("identity"),
                    "binding": "annual OAuth (exact generation revision)" if annual_fallback else
                    "enrolled login (email-matched native folder)"},
        "windows": [_claude_window(row) for row in raw.get("windows") or []],
        "balances": _claude_balances(raw),
        "banked_resets": raw.get("reset_credits"),
        "capabilities": _static_capabilities("claude", account, raw),
        "provider_data": {"opus_separate": raw.get("opus_separate"),
                          "extra_usage": copy.deepcopy(extra),
                          "frame_line": (re.sub(r"\b[0-9a-f]{24,64}\b", "<identity>", _clean_text(raw.get("_frame_line")) or "")
                                         if raw.get("_frame_line") is not None else None),
                          "needs_login": raw.get("needs_login"),
                           **{k: raw[k] for k in ("login", "credential_binding", "native_quota", "native_overage", "monthly")
                              if isinstance(raw.get(k), dict)},
                           **{k: raw[k] for k in ("reset_credits_observed_at", "reset_credits_age_seconds",
                                                  "reset_credits_stale") if k in raw},
                          "account_stamp": {"label": stamp.get("label"), "epoch": stamp.get("epoch"),
                                            "identity": stamp.get("identity")}},
        "_now": ctx.now,
    })
    if status == "refresh_triggered" and transformed.get("retry_at") is None:
        transformed["retry_at"] = ctx.now + 60
    result = conform(transformed, account)
    if result["banked_resets"] is not None:
        clears = {"seven_day": "weekly"}
        if any(w["id"] == "weekly:fable" for w in result["windows"]):
            clears["seven_day_overage_included"] = "weekly:fable"
        for grant in result["banked_resets"]:
            grant["clears"] = [clears.get(c, c) for c in grant["clears"]]
    _expire_windows(result, ctx.now)
    return result


def _chatgpt_window(row: Any) -> dict | None:
    if not isinstance(row, dict):
        return None
    from allocator_providers import normalize_window_identity
    meta = normalize_window_identity("chatgpt", row)
    percent = _num(row.get("percent"))
    return {"id": meta["id"], "label": _clean_text(meta["label"]) or meta["id"],
            "kind": meta["kind"], "seconds": meta["seconds"], "unit": "percent",
            "used": percent, "limit": 100 if percent is not None else None,
            "remaining": round(100 - percent, 2) if percent is not None else None, "percent_used": percent,
            "percent_resolution": None, "resets_at": row.get("resets_at"), "reset_semantics": "timestamp",
            "scope": meta["scope"], "model": meta["model"]}


def _quota_state(raw: dict) -> str:
    stamp = raw.get("account") if isinstance(raw.get("account"), dict) else {}
    explicit = stamp.get("quota_state") or raw.get("quota_state")
    if explicit in ("mapped", "unmapped", "unverified", "invalid", "unknown"):
        return explicit
    if raw.get("error_kind") == "registry_invalid" or stamp.get("error_kind") == "registry_invalid":
        return "invalid"
    binding = str(stamp.get("binding") or "")
    if "UNVERIFIED" in binding.upper():
        return "unverified"
    if stamp.get("label") and stamp.get("opencode_credential_id"):
        return "mapped"
    if stamp.get("label"):
        return "unmapped"
    return "unknown"


# @beacon[
#   id=oc-subscriptions@normalize_chatgpt,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Normalize today's composed ChatGPT account reading, including model windows, banked weekly resets, tri-state binding and model availability, with no Codex home or cache key.,
# ]
def normalize_chatgpt(account: Account, raw: dict, ctx: Context) -> dict:
    from allocator_providers import is_auth_error_code
    error_code = raw.get("error_code")
    http_status = raw.get("http_status")
    auth = (raw.get("needs_login") is True
            or is_auth_error_code("openai", error_code)
            or http_status == 401)
    unenrolled = raw.get("unenrolled") is True
    if auth or unenrolled:
        status = "auth_needed"
    elif raw.get("rate_limited") is True:
        status = "rate_limited"
    elif raw.get("ok") is True and not raw.get("stale"):
        status = "ok"
    elif raw.get("stale") is True:
        status = "stale"
    else:
        status = "unavailable"
    error = raw.get("error")
    if unenrolled and error:
        error = f"{error}; run CODEX_HOME=<home> codex login and bind the login in chatgpt-accounts.json"
    stamp = raw.get("account") if isinstance(raw.get("account"), dict) else {}
    transformed = dict(raw)
    transformed.update({
        "status": status, "error": error, "source": SOURCE["chatgpt"],
        "account": {"label": stamp.get("label"), "identity": stamp.get("opencode_credential_id"),
                    "active": stamp.get("active"), "binding": stamp.get("binding") or "configured ChatGPT account"},
        "windows": [_chatgpt_window(row) for row in raw.get("windows") or []],
        "balances": [], "banked_resets": raw.get("reset_credits"),
        "capabilities": _static_capabilities("chatgpt", account, raw),
        "provider_data": {"plan_type": raw.get("plan"), "limit_reached": raw.get("limit_reached"),
                          "token_expires_at": raw.get("token_expires_at"), "quota_state": _quota_state(raw),
                          "account_stamp": {"label": stamp.get("label"),
                                            "opencode_credential_id": stamp.get("opencode_credential_id"),
                                            "active_credential_id": stamp.get("active_credential_id"),
                                            "active_credential_label": stamp.get("active_credential_label"),
                                            "active_label": stamp.get("active_label")}},
        "_now": ctx.now,
    })
    result = conform(transformed, account)
    if result["banked_resets"] is not None:
        for grant in result["banked_resets"]:
            grant["count"] = 1
            grant["clears"] = ["weekly"]
    _expire_windows(result, ctx.now)
    return result


def _read_claude_raw(account: Account, options: ReadOptions, ctx: Context) -> dict:
    import oc_usage
    meter = ctx.claude_meter()
    raw, frame, resolved = oc_usage.account_usage(account.label, force=options.force, renew=options.renew == "deliberate",
                                                  return_account=True, meter=meter)
    raw = dict(raw)
    if frame:
        raw["_frame_line"] = frame
    login = meter.logins().get(account.label)
    if login is not None:
        raw["login"] = login
    if options.renew == "auto":
        oc_usage._apply_claude_renewal(resolved, raw)
    return raw


def _renew_claude(account: Account, ctx: Context) -> dict:
    return _read_claude_raw(account, ReadOptions(renew="deliberate"), ctx)


def _context_get(ctx: Context) -> Callable[..., Any]:
    def get(path: str, timeout: int = 10) -> Any:
        if path != "/api/integration":
            raise ValueError("subscription readers may read only the public integration list")
        return ctx.integrations()
    return get


def _read_chatgpt_raw(account: Account, options: ReadOptions, ctx: Context) -> dict:
    import oc_usage
    return oc_usage.chatgpt_account_usage(None if account.label == "default" else account.label,
                                          force_refresh=options.force, get=_context_get(ctx))


def _read_new_raw(provider: str, account: Account, options: ReadOptions, ctx: Context) -> dict:
    """Call the existing provider reader; Neon uses cached public identity, never a credential.
    An ordinary read hands its result to the declared meter wake once; renew='never' and forced reads never wake."""
    import oc_usage
    credential_id = account.credentials[0].get("id")
    allow_wake = options.renew == "auto"
    if provider == "kimi":
        raw = oc_usage.oc_usage_kimi.kimi_usage(credential_id=credential_id, force=options.force, wake=allow_wake)
    elif provider == "zai":
        raw = oc_usage.oc_usage_zai.zai_usage(credential_id=credential_id, force=options.force, wake=allow_wake)
    elif provider == "grok":
        raw = oc_usage.oc_usage_grok.grok_usage(credential_id=credential_id, force=options.force)
    elif provider == "openrouter":
        raw = oc_usage.oc_usage_openrouter.openrouter_usage(
            credential_id=credential_id, force=options.force, wake=allow_wake,
            warn_below_usd=account.settings["warn_below_usd"])
    elif provider == "ollama":
        raw = oc_usage.oc_usage_ollama.ollama_usage(credential_id=credential_id, force=options.force, wake=allow_wake)
    elif provider == "opendesign":
        raw = oc_usage.oc_usage_opendesign.opendesign_usage(force=options.force, wake=allow_wake)
    elif provider == "opencode-go":
        raw = oc_usage.oc_usage_go.go_usage(credential_id=credential_id, force=options.force, wake=allow_wake)
    elif provider == "commandcode":
        raw = oc_usage.oc_usage_cmdcode.cmdcode_usage(credential_id=credential_id, force=options.force, wake=allow_wake)
    elif provider == "neon":
        import oc_usage_neon
        raw = oc_usage_neon.neon_usage(account=account.label, identity=credential_id, now=ctx.now, wake=allow_wake)
    elif provider == "ledger":
        raw = oc_usage.oc_usage_ledger.ledger_usage(account.label, account.settings)
    else:
        raise RegistryError(f"unknown provider {provider!r}")
    if provider in ("grok", "ledger") and allow_wake and not options.force:
        import oc_usage_wake
        raw = oc_usage_wake.after_read(provider, raw, label=account.label, credential_id=credential_id)
    return raw


def _new_reader(provider: str) -> Callable[[Account, ReadOptions, Context], dict]:
    return lambda account, options, ctx: _read_new_raw(provider, account, options, ctx)


def _claude_capabilities(account: Account, raw: dict | None) -> dict:
    return _static_capabilities("claude", account, raw)


def _chatgpt_capabilities(account: Account, raw: dict | None) -> dict:
    return _static_capabilities("chatgpt", account, raw)


def _new_capabilities(provider: str) -> Callable[[Account, dict | None], dict]:
    return lambda account, raw: _static_capabilities(provider, account, raw)


def _new_discover(provider: str) -> Callable[[Context], list[Account]]:
    return lambda ctx: _discover_opencode(ctx, provider)


def _new_active(provider: str) -> Callable[[list[Account], Context], dict[str, bool | None]]:
    return lambda rows, ctx: _active_opencode(rows, ctx, provider)


def _new_normalize(account: Account, raw: dict, ctx: Context) -> dict:
    return conform(raw, account)


# @beacon[
#   id=oc-subscriptions@ADAPTERS,
#   slice_labels=opc-basic,opc-neon-usage,opc-provider-billing,
#   kind=ast,
#   comment=Built-in account adapters in display order; Neon joins persisted native_verified identities to the local meter and derives active state from antigravity.login_account() without credential extraction or automated switching.,
# ]
ADAPTERS: dict[str, Adapter] = {a.provider: a for a in (
    Adapter("claude", "Claude Max", "enrolled", None, {}, "claude", _discover_claude, _active_claude,
            _read_claude_raw, normalize_claude, _claude_capabilities, _renew_claude),
    Adapter("chatgpt", "ChatGPT plan", "enrolled", None, {}, "chatgpt", _discover_chatgpt, _active_chatgpt,
            _read_chatgpt_raw, normalize_chatgpt, _chatgpt_capabilities),
    Adapter("kimi", "Kimi Code", "opencode", "kimi-code-plan-global", {"region": "global"}, "kimi",
            _new_discover("kimi"), _new_active("kimi"), _new_reader("kimi"), _new_normalize, _new_capabilities("kimi")),
    Adapter("zai", "Z.AI GLM Coding Plan", "opencode", "zai-coding-plan", {}, "zai",
            _new_discover("zai"), _new_active("zai"), _new_reader("zai"), _new_normalize, _new_capabilities("zai")),
    Adapter("grok", "Grok", "opencode", "xai", {}, "grok",
            _new_discover("grok"), _new_active("grok"), _new_reader("grok"), _new_normalize, _new_capabilities("grok")),
    Adapter("openrouter", "OpenRouter", "opencode", "openrouter", {"warn_below_usd": 50}, "openrouter",
            _new_discover("openrouter"), _new_active("openrouter"), _new_reader("openrouter"), _new_normalize,
            _new_capabilities("openrouter")),
    Adapter("ollama", "Ollama Cloud", "opencode", "ollama-cloud", {}, "ollama",
            _new_discover("ollama"), _new_active("ollama"), _new_reader("ollama"), _new_normalize,
            _new_capabilities("ollama")),
    Adapter("opendesign", "Open Design", "vela", "opendesign", {}, "opendesign",
            lambda ctx: [], lambda rows, ctx: {a.id: None for a in rows},
            _new_reader("opendesign"), _new_normalize, _new_capabilities("opendesign")),
    Adapter("opencode-go", "OpenCode Go", "opencode", "opencode-go", {}, "opencode-go",
            _new_discover("opencode-go"), _new_active("opencode-go"), _new_reader("opencode-go"),
            _new_normalize, _new_capabilities("opencode-go")),
    Adapter("commandcode", "Command Code", "opencode", "commandcode", {}, "commandcode",
            _new_discover("commandcode"), _new_active("commandcode"), _new_reader("commandcode"),
            _new_normalize, _new_capabilities("commandcode")),
    Adapter("neon", "Neon", "local", None, {"selected_at": None}, "neon", _discover_neon,
            _active_neon,
            _new_reader("neon"), _new_normalize,
            _new_capabilities("neon")),
    Adapter("ledger", "Usage-ledger estimate", "ledger", None,
            {"providers": None, "limits": None, "windows": None, "concurrency": None}, "ledger",
            lambda ctx: [], lambda rows, ctx: {a.id: None for a in rows}, _new_reader("ledger"), _new_normalize,
            _new_capabilities("ledger")),
)}


_NO_RAW = object()


def _read_usage_account(item: Account, options: ReadOptions, ctx: Context, raw: Any = _NO_RAW,
                        raw_readings: dict[str, dict] | None = None) -> dict:
    adapter = ADAPTERS[item.provider]
    try:
        active = adapter.active([item], ctx).get(item.id)
    except Exception:  # noqa: BLE001
        active = None
    if not item.enabled:
        raw = {"status": "disabled", "windows": [], "balances": [], "notes": []}
    elif raw is _NO_RAW:
        try:
            raw = adapter.read_raw(item, options, ctx)
        except Exception as exc:  # noqa: BLE001 - exception text may contain a response body or secret
            raw = {"status": "unavailable", "error": f"{item.provider} reader failed ({type(exc).__name__})",
                   "windows": [], "balances": []}
    if raw_readings is not None:
        raw_readings[item.id] = raw
    try:
        reading = adapter.normalize(item, raw, ctx)
    except Exception as exc:  # noqa: BLE001
        reading = conform({"status": "unavailable", "error": f"{item.provider} reader failed ({type(exc).__name__})"},
                          item)
    reading["account"]["active"] = active
    reading["capabilities"] = adapter.capabilities(item, raw)
    if isinstance(raw, dict) and isinstance(raw.get("wake"), dict):
        # Additive: a meter wake in flight, or its failure and next try (oc_usage_wake.annotate).
        reading["wake"] = {key: _clean_text(value) if isinstance(value, str) else value
                           for key, value in raw["wake"].items()
                           if key in ("status", "reason", "what", "retry_at", "error")}
    try:
        from usage_db_quota import attach_pace
        attach_pace(reading)  # pace per window/balance and the peak clock; additive, None without the database
    except Exception:  # noqa: BLE001 - a reading never fails for lack of pace
        for window in reading.get("windows") or []:
            if isinstance(window, dict):
                window.setdefault("pace", None)
        reading.setdefault("peak", None)
    return reading


def _read_selected(registry: Registry, provider: str | None = None, *, providers: Any = None,
                   force: bool = False, renew: str = "auto", ctx: Context | None = None,
                   raw_readings: dict[str, dict] | None = None) -> list[dict]:
    """Read a registry selection, reusing any caller-supplied raw readings by account id."""
    if provider is not None and provider not in ADAPTERS:
        raise RegistryError(f"unknown provider {provider!r}; built-in: {', '.join(PROVIDERS)}")
    if renew not in RENEW_VALUES:
        raise RegistryError(f"renew must be one of {', '.join(sorted(RENEW_VALUES))}")
    wanted = set(providers) if providers is not None else None
    selected = [a for a in registry.accounts
                if (provider is None or a.provider == provider) and (wanted is None or a.provider in wanted)]
    ctx = ctx or Context()
    groups = [[a for a in selected if a.provider == name] for name in PROVIDERS]
    groups = [group for group in groups if group]
    options = ReadOptions(force=force, renew=renew)

    def read_group(group: list[Account]) -> list[dict]:
        return [_read_usage_account(item, options, ctx, raw_readings.get(item.id, _NO_RAW)
                                    if raw_readings is not None else _NO_RAW, raw_readings)
                for item in group]

    if len(groups) < 2:
        return read_group(groups[0]) if groups else []
    with ThreadPoolExecutor(max_workers=len(groups)) as pool:
        readings = list(pool.map(read_group, groups))
    return [reading for group in readings for reading in group]


# @beacon[
#   id=oc-subscriptions@read_usage,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Read one normalized account through its adapter; Neon shares the durable hourly refresh before discovery and failures remain secret-free evidence.,
# ]
def read_usage(ref: str, *, force: bool = False, renew: str = "auto") -> dict:
    """Read one normalized account; Neon refreshes only through the shared hourly owner."""
    if ref.startswith("neon:"):
        import oc_usage_neon
        oc_usage_neon.refresh_native_quota()
    if renew not in RENEW_VALUES:
        raise RegistryError(f"renew must be one of {', '.join(sorted(RENEW_VALUES))}")
    ctx = Context()
    item = _resolve_account(_current_registry(), ref)
    return _read_usage_account(item, ReadOptions(force=force, renew=renew), ctx)


# @beacon[
#   id=oc-subscriptions@read_all,
#   slice_labels=opc-basic,opc-neon-usage,opc-provider-billing,
#   kind=ast,
#   comment=Read selected normalized accounts in fixed order; Neon callers share one persistent hourly quota allowance before account discovery.,
# ]
def read_all(provider: str | None = None, *, force: bool = False, renew: str = "auto") -> list[dict]:
    """Read normalized accounts, including cached Neon observations with one global hourly refresh."""
    if provider is None or provider == "neon":
        import oc_usage_neon
        oc_usage_neon.refresh_native_quota()
    return _read_selected(_current_registry(), provider, force=force, renew=renew)


def renew(ref: str) -> dict:
    item = account(ref)
    adapter = ADAPTERS[item.provider]
    reading = read_usage(ref, renew="deliberate")
    if adapter.renew is None:
        note = ("Codex renewal is automatic on the ordinary read" if item.provider == "chatgpt"
                else "this provider has no deliberate renewal")
        reading["notes"].append(note)
    return reading


# =============================================================================
# UNIT 5 / P7 · SNAPSHOT SECTION — one normalized view for agents and the watch.
# =============================================================================
def _snapshot_from_readings(registry: Registry, readings: list[dict], generated_at: float,
                            provider: str | None = None) -> dict:
    """Project already-read normalized accounts into the public snapshot envelope."""
    providers = []
    for name in PROVIDERS:
        if provider is not None and name != provider:
            continue
        group = [reading for reading in readings if reading.get("provider") == name]
        active = next((reading["id"] for reading in group
                       if isinstance(reading.get("account"), dict) and reading["account"].get("active") is True), None)
        providers.append({"provider": name, "title": ADAPTERS[name].title,
                          "quota_kind": _static_capabilities(name, None)["quota_kind"], "active": active,
                          "accounts": [reading["id"] for reading in group]})
    return {"schemaVersion": 1, "generated_at": generated_at, "registry": _registry_json(registry),
            "providers": providers, "accounts": readings}


# @beacon[
#   id=oc-subscriptions@snapshot,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Build the normalized account snapshot; Neon uses its sole hourly owner and operator-declared selection stays distinct from native identity verification.,
# ]
def snapshot(provider: str | None = None, *, force: bool = False) -> dict:
    if provider is not None and provider not in ADAPTERS:
        raise RegistryError(f"unknown provider {provider!r}; built-in: {', '.join(PROVIDERS)}")
    if provider is None or provider == "neon":
        import oc_usage_neon
        oc_usage_neon.refresh_native_quota()
    registry = _current_registry()
    ctx = Context()
    readings = _read_selected(registry, provider, force=force, renew="never" if force else "auto", ctx=ctx)
    return _snapshot_from_readings(registry, readings, time.time(), provider)
# ================================== END UNIT 5 ================================


# =============================================================================
# UNIT 7 / P9 · SWITCHING SECTION — wrappers over the existing account engines.
# =============================================================================
SWITCH_MODES: dict[str, tuple[str, ...]] = {"claude": ("new_work", "migrate"), "chatgpt": ("activate",)}
UNSUPPORTED_SWITCH_REASONS = {
    "grok": "no second Grok subscription is enrolled to prove activation and rollback; the other xAI credential is metered API billing, not a subscription switch",
    "kimi": "no second Kimi subscription is enrolled to prove activation and rollback, and no concurrency or refusal probe is permitted",
    "zai": "no second subscription is enrolled to prove activation and rollback",
    "openrouter": "no second key on the prepaid account is enrolled to prove a switch, and creating a key is outside this build",
    "ollama": "no second Ollama Cloud subscription is enrolled to prove activation and rollback",
    "opendesign": "the meter reads the saved Vela prod control login; inference keeps its separate OpenCode key",
    "opencode-go": "no second Go subscription is enrolled to prove activation and rollback",
    "commandcode": "no second Command Code subscription is enrolled to prove activation and rollback",
    "neon": "Dan selects the account through the official native sign-in flow; no automatic switching is implemented",
    "ledger": "a usage-ledger estimate has no login of its own; switch the provider's own account instead",
}


def _switch_result(item: Account, mode: str | None, phase: str, attempted: bool, from_id: str | None,
                   detail: str, proof: dict | None = None, command: str | None = None,
                   native: dict | None = None) -> dict:
    return {"schemaVersion": 1, "ok": phase in {"confirmed", "unchanged"}, "id": item.id, "mode": mode,
            "phase": phase, "attempted": bool(attempted), "from": from_id,
            "detail": _clean_text(detail) or f"{item.provider} switch failed", "proof": proof,
            "command": command, "native": native or {}}


def _expected_account(registry: Registry, item: Account, expected_active: str | None) -> Account | None:
    if expected_active is None:
        return None
    expected = _resolve_account(registry, expected_active)
    if expected.provider != item.provider:
        raise RegistryError(f"expected active account {expected.id} is not a {item.provider} account")
    return expected


def _claude_selector(row: Any) -> dict | None:
    if not isinstance(row, dict) or not isinstance(row.get("label"), str):
        return None
    return {"label": row.get("label"), "identity": row.get("identity"), "epoch": row.get("epoch")}


def _claude_native(native: dict) -> dict:
    running = []
    for row in native.get("running_accounts") or []:
        if not isinstance(row, dict):
            continue
        running.append({"label": row.get("label"), "identity": row.get("identity"),
                        "epoch": row.get("epoch"), "count": row.get("count")})
    return {"action": native.get("action"), "changed": native.get("changed"),
            "restarted": native.get("restarted"), "account": _claude_selector(native.get("account")),
            "running_accounts": running,
            "running_accounts_available": native.get("running_accounts_available")}


def _switch_claude(item: Account, mode: str, expected_active: str | None,
                   registry: Registry, ctx: Context) -> dict:
    if mode == "migrate":
        try:
            previous_label = ctx.selected_account().get("label")
        except Exception:  # noqa: BLE001
            previous_label = None
        command = f"oc.sh claude_restart --account {item.label} --close-idle"
        return _switch_result(
            item, mode, "manager_action", False, f"claude:{previous_label}" if previous_label else None,
            "the Manager must run this guarded Claude migration as the last act of its turn; "
            "the registry did not restart or switch anything", command=command)

    expected = _expected_account(registry, item, expected_active)
    try:
        before = ctx.selected_account()
        before_label = before.get("label")
    except Exception as exc:  # noqa: BLE001
        if expected is not None:
            return _switch_result(item, mode, "failed", False, None,
                                  f"the current Claude default could not be read ({type(exc).__name__}); nothing was selected")
        before, before_label = {}, None
    from_id = f"claude:{before_label}" if before_label else None
    if expected is not None and before_label != expected.label and before_label != item.label:
        return _switch_result(item, mode, "conflict", False, from_id,
                              f"the Claude default changed since this view; expected {expected.label}, "
                              f"found {before_label or 'unknown'}; nothing was selected")

    import oc_claude_accounts
    from oc_backend import SeatError
    try:
        native = oc_claude_accounts.use(item.label)
    except (ValueError, OSError, RuntimeError, SeatError) as exc:
        return _switch_result(item, mode, "failed", True, from_id, str(exc))
    selector = _claude_selector(native.get("account"))
    public_native = _claude_native(native)
    if selector is None or selector["label"] != item.label:
        actual = selector["label"] if selector else "unknown"
        return _switch_result(item, mode, "failed", True, from_id,
                              f"the Claude selector readback did not confirm {item.label}; found {actual}",
                              proof=selector, native=public_native)
    changed = native.get("changed") is True
    phase = "confirmed" if changed else "unchanged"
    detail = (f"{item.label} is now Claude's default for new work" if changed else
              f"{item.label} is already Claude's default for new work; selector readback confirmed it")
    detail += "; running and admitted sessions keep their login; no restart or model call."
    return _switch_result(item, mode, phase, changed, from_id, detail,
                          proof=selector, native=public_native)


def _chatgpt_proof(proof: Any) -> dict | None:
    if not isinstance(proof, dict):
        return None
    result = {key: proof.get(key) for key in
              ("credential_id", "model", "answer", "scope", "probed", "cleanupWarning") if key in proof}
    if isinstance(proof.get("locations"), list):
        result["location_count"] = len(proof["locations"])
    if result.get("cleanupWarning") is not None:
        result["cleanupWarning"] = _clean_text(result["cleanupWarning"])
    return result


def _chatgpt_native(native: dict) -> dict:
    result = {key: native.get(key) for key in
              ("ok", "phase", "attempted", "fromCredentialId", "label", "nativeProblem", "restored")
              if key in native}
    for key in ("detail", "error"):
        if key in native:
            result[key] = _clean_text(native.get(key))
    for key in ("proof", "rollbackProof"):
        if key in native:
            result[key] = _chatgpt_proof(native.get(key))
    if isinstance(native.get("activeAtFinish"), dict):
        active = native["activeAtFinish"]
        result["activeAtFinish"] = {key: active.get(key) for key in
                                    ("known", "credential_id", "credential_label")}
    return result


def _chatgpt_account_id(ctx: Context, credential_id: Any) -> str | None:
    if not isinstance(credential_id, str):
        return None
    try:
        registry = ctx.chatgpt_registry() or {}
    except Exception:  # noqa: BLE001
        return None
    for label, binding in registry.items():
        if getattr(binding, "credential_id", None) == credential_id:
            return f"chatgpt:{label}"
    return None


def _switch_chatgpt(item: Account, mode: str, expected_active: str | None,
                    registry: Registry, ctx: Context) -> dict:
    expected = _expected_account(registry, item, expected_active)
    import chatgpt_accounts
    import chatgpt_readiness
    import oc_chatgpt_accounts
    try:
        target = chatgpt_accounts.account_for_label(item.label)
        expected_credential = None
        if expected is not None:
            expected_binding = chatgpt_accounts.account_for_label(expected.label)
            expected_credential = expected_binding.credential_id
            if not expected_credential:
                raise RegistryError(f"expected active account {expected.id} has no mapped OpenCode credential")
        native = oc_chatgpt_accounts.use_account(target, expected_active_id=expected_credential)
    except (chatgpt_readiness.ReadinessError, chatgpt_accounts.RegistryError) as exc:
        return _switch_result(item, mode, "failed", False, None, str(exc))

    from_id = _chatgpt_account_id(ctx, native.get("fromCredentialId"))
    attempted = native.get("attempted") is True
    if native.get("ok"):
        phase = "confirmed" if attempted else "unchanged"
    elif native.get("restored") is True:
        phase = "restored"
    elif native.get("phase") in {"conflict", "changed"}:
        phase = "conflict"
    else:
        phase = "failed"
    proof = _chatgpt_proof(native.get("proof") or native.get("rollbackProof"))
    detail = native.get("detail") or "ChatGPT switch failed"
    return _switch_result(item, mode, phase, attempted, from_id, detail,
                          proof=proof, native=_chatgpt_native(native))


SWITCHES: dict[str, Callable] = {"claude": _switch_claude, "chatgpt": _switch_chatgpt}


# @beacon[
#   id=oc-subscriptions@switch_account,
#   slice_labels=opc-basic,opc-claude-seats,opc-provider-billing,
#   kind=ast,
#   comment=Use existing Claude and GPT selection engines or Neon's native sign-in instructions; explicit mode record writes a dated operator declaration and changes no authentication.,
# ]
def switch_account(ref: str, mode: str | None = None, *, expected_active: str | None = None) -> dict:
    """Use existing selection engines; Neon returns explicit native sign-in instructions only."""
    registry = _current_registry()
    item = _resolve_account(registry, ref)
    if item.provider == "neon":
        if mode == "record":
            declaration = declare_neon(ref)
            return _switch_result(item, "record", "confirmed", False, None,
                                  "Recorded your declaration of the current native login. "
                                  "Authentication was not changed or independently verified.",
                                  proof=declaration)
        if mode not in (None, "manual"):
            raise RegistryError("Neon selection supports manual sign-in instructions or mode record after you sign in")
        return _switch_result(item, "manual", "manager_action", False, None,
                              "Run the official native sign-in command and choose the intended account. "
                              "The registry did not change authentication; running work is not interrupted.",
                              command="agy acp --login",
                              proof={"identity": item.credentials[0].get("id"), "label": item.label})
    modes = SWITCH_MODES.get(item.provider, ())
    selected_mode = (modes[0] if modes else None) if mode is None else mode
    wrapper = SWITCHES.get(item.provider)
    if wrapper is None:
        return _switch_result(item, selected_mode, "unsupported", False, None,
                              UNSUPPORTED_SWITCH_REASONS[item.provider])
    if selected_mode not in modes:
        raise RegistryError(f"{item.provider} switch mode must be one of {', '.join(modes)}")
    try:
        return wrapper(item, selected_mode, expected_active, registry, Context())
    except RegistryError:
        raise
    except Exception as exc:  # noqa: BLE001 - native exceptions may carry secrets or response bodies
        return _switch_result(item, selected_mode, "failed", True, None,
                              f"{item.provider} switch failed ({type(exc).__name__})")


# @beacon[
#   id=oc-subscriptions@use_command,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Emit the normalized subscription switch result as JSON or a short detail plus any Manager command; confirmed and unchanged exit zero, every other phase exits one.,
# ]
def _use_command(args: argparse.Namespace) -> int:
    try:
        result = switch_account(args.ref, mode=args.mode)
    except RegistryError as exc:
        if args.json:
            print(json.dumps({"ok": False, "phase": "failed", "detail": str(exc)}, ensure_ascii=False))
        else:
            print(str(exc))
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(result["detail"])
        if result["command"]:
            print(result["command"])
    return 0 if result["phase"] in {"confirmed", "unchanged"} else 1
# ================================== END UNIT 7 ================================


def _compact_number(value: Any, digits: int = 2) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    rounded = round(float(value), digits)
    if rounded == 0:
        return 0
    return int(rounded) if rounded.is_integer() else rounded


def _epoch_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return int(round(value))


def _compact_pace(pace: Any) -> dict | None:
    if not isinstance(pace, dict):
        return None
    out: dict[str, Any] = {}
    state = pace.get("state")
    if isinstance(state, str) and state:
        out["state"] = state
    hours_left = _compact_number(pace.get("hours_left"), 1)
    if hours_left is not None:
        out["hours_left"] = hours_left
    line_per_hour = _compact_number(pace.get("line_per_hour"), 2)
    if line_per_hour is not None:
        out["line_per_hour"] = line_per_hour
    burn = pace.get("burn_per_hour")
    if isinstance(burn, dict):
        for key in ("h24", "h6", "h1"):
            entry = burn.get(key)
            rate = _compact_number(entry.get("rate") if isinstance(entry, dict) else entry, 2)
            if rate is not None:
                out["burn_per_hour"] = rate
                break
    else:
        rate = _compact_number(burn, 2)
        if rate is not None:
            out["burn_per_hour"] = rate
    projected = pace.get("projected_percent_at_reset")
    if isinstance(projected, dict):
        for key in ("h24", "h6", "h1"):
            val = _compact_number(projected.get(key), 1)
            if val is not None:
                out["projected_pct"] = val
                break
    if pace.get("estimated") is True:
        out["estimated"] = True
    return out or None


def _compact_window(window: dict) -> dict:
    out: dict[str, Any] = {"id": window.get("id")}
    if window.get("model"):
        out["model"] = window["model"]
    unit = window.get("unit")
    pct = _compact_number(window.get("percent_used"), 1)
    if unit and unit != "percent":
        out["unit"] = unit
        used = _compact_number(window.get("used"), 2)
        limit = _compact_number(window.get("limit"), 2)
        remaining = _compact_number(window.get("remaining"), 2)
        if used is not None:
            out["used"] = used
        if limit is not None:
            out["limit"] = limit
        if remaining is not None:
            out["remaining"] = remaining
        if pct is not None:
            out["percent_used"] = pct
        elif used is None and limit is None and remaining is None:
            out["percent_used"] = None
    else:
        out["percent_used"] = pct
        remaining = _compact_number(window.get("remaining"), 1)
        if remaining is not None:
            out["remaining"] = remaining
    resets_at = _epoch_int(window.get("resets_at"))
    if resets_at is not None:
        out["resets_at"] = resets_at
    pace = _compact_pace(window.get("pace"))
    if pace:
        out["pace"] = pace
    return out


def _compact_balance(balance: dict) -> dict | None:
    if balance.get("enabled") is False:
        return None
    out: dict[str, Any] = {"id": balance.get("id")}
    if balance.get("currency"):
        out["currency"] = balance["currency"]
    remaining = _compact_number(balance.get("remaining"), 2)
    total = _compact_number(balance.get("total"), 2)
    used = _compact_number(balance.get("used"), 2)
    if remaining is not None:
        out["remaining"] = remaining
    if total is not None:
        out["total"] = total
    if remaining is None and used is not None:
        out["used"] = used
    if balance.get("low") is True:
        out["low"] = True
        warn = _compact_number(balance.get("warn_below"), 2)
        if warn is not None:
            out["warn_below"] = warn
    resets_at = _epoch_int(balance.get("resets_at"))
    if resets_at is not None:
        out["resets_at"] = resets_at
    pace = balance.get("pace")
    if isinstance(pace, dict) and isinstance(pace.get("burn_per_day"), dict):
        burn_per_day: dict[str, int | float] = {}
        for key in ("d1", "d7"):
            entry = pace["burn_per_day"].get(key)
            rate = _compact_number(entry.get("rate") if isinstance(entry, dict) else entry, 2)
            if rate is not None:
                burn_per_day[key] = rate
        if burn_per_day:
            out["burn_per_day"] = burn_per_day
    return out


def _compact_account(reading: dict) -> dict:
    acct = reading.get("account") if isinstance(reading.get("account"), dict) else {}
    out: dict[str, Any] = {"id": reading.get("id"), "provider": reading.get("provider"),
                           "status": reading.get("status")}
    if acct.get("active") is True:
        out["active"] = True
    if reading.get("stale") is True and reading.get("status") != "stale":
        out["stale"] = True
    age = _epoch_int(reading.get("age_seconds"))
    if age is not None:
        out["age_seconds"] = age
    if reading.get("error"):
        out["error"] = reading["error"]
    retry_at = _epoch_int(reading.get("retry_at"))
    if retry_at is not None:
        out["retry_at"] = retry_at
    windows = [_compact_window(w) for w in (reading.get("windows") or []) if isinstance(w, dict)]
    if windows:
        out["windows"] = windows
    balances = [cb for b in (reading.get("balances") or [])
                if isinstance(b, dict) and (cb := _compact_balance(b)) is not None]
    if balances:
        out["balances"] = balances
    if isinstance(reading.get("peak"), dict):
        peak: dict[str, Any] = {}
        for key, value in reading["peak"].items():
            if value is None:
                continue
            peak[key] = _epoch_int(value) if key in ("next_start", "next_end", "ends_at") else value
        if peak:
            out["peak"] = peak
    if isinstance(reading.get("models"), dict):
        unavailable: dict[str, dict[str, Any]] = {}
        for name, fact in reading["models"].items():
            if isinstance(fact, dict) and fact.get("available") is False:
                entry: dict[str, Any] = {"available": False}
                avail_at = _epoch_int(fact.get("available_at"))
                if avail_at is not None:
                    entry["available_at"] = avail_at
                unavailable[name] = entry
        if unavailable:
            out["models"] = unavailable
    pd = reading.get("provider_data") if isinstance(reading.get("provider_data"), dict) else {}
    login = pd.get("login") if isinstance(pd.get("login"), dict) else None
    if login and login.get("warning"):
        warning = _clean_text(login["warning"])
        if warning:
            out["login_warning"] = warning
    overage = pd.get("native_overage") if isinstance(pd.get("native_overage"), dict) else None
    if overage and overage.get("state") == "allowed":
        out["overage"] = "allowed"
    if pd.get("limit_reached") is True:
        out["limit_reached"] = True
    if pd.get("validation_required") is True:
        out["validation_required"] = True
    if pd.get("last_read_error") and pd["last_read_error"] != reading.get("error"):
        err = _clean_text(pd["last_read_error"])
        if err:
            out["last_read_error"] = err
    if pd.get("eligible") is False:
        out["eligible"] = False
    if pd.get("model_covered") is False:
        out["model_covered"] = False
    unpriced = pd.get("unpriced_calls")
    if isinstance(unpriced, int) and not isinstance(unpriced, bool) and unpriced > 0:
        out["unpriced_calls"] = unpriced
    return out


def _compact_snapshot(result: dict, *, include_all: bool = False) -> dict:
    """Project the full normalized snapshot into a concise CLI JSON view."""
    accounts: list[dict] = []
    omitted_disabled = 0
    for reading in result.get("accounts") or []:
        if not include_all and reading.get("status") == "disabled":
            omitted_disabled += 1
            continue
        accounts.append(_compact_account(reading))
    raw_providers = result.get("providers") or []
    present = {acct["provider"] for acct in accounts}
    providers: list[dict[str, Any]] = []
    for row in raw_providers:
        name = row.get("provider")
        if name not in present and len(raw_providers) > 1:
            continue
        entry: dict[str, Any] = {"provider": name}
        if row.get("active"):
            entry["active"] = row["active"]
        providers.append(entry)
    out: dict[str, Any] = {"schemaVersion": result.get("schemaVersion", 1)}
    generated_at = _epoch_int(result.get("generated_at"))
    if generated_at is not None:
        out["generated_at"] = generated_at
    reg = result.get("registry") if isinstance(result.get("registry"), dict) else {}
    reg_out: dict[str, Any] = {}
    if reg.get("error"):
        reg_out["error"] = reg["error"]
    if reg.get("warnings"):
        reg_out["warnings"] = list(reg["warnings"])
    if reg_out:
        out["registry"] = reg_out
    out["providers"] = providers
    if omitted_disabled:
        out["omitted_disabled"] = omitted_disabled
    out["accounts"] = accounts
    return out


# @beacon[
#   id=oc-subscriptions@snapshot_command,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Print concise actionable subscription snapshot JSON (omitting disabled accounts unless --all, dropping static/diagnostic bloat); exit zero when any selected account reading is ok, otherwise one.,
# ]
def _snapshot_command(args: argparse.Namespace) -> int:
    result = snapshot(provider=args.provider, force=args.refresh_only)
    view = _compact_snapshot(result, include_all=bool(getattr(args, "all", False)))
    print(json.dumps(view, ensure_ascii=False, separators=(",", ":")))
    return 0 if any(reading.get("ok") is True for reading in result["accounts"]) else 1


def _registry_json(registry: Registry) -> dict:
    return {"source": registry.source, "path": registry.path, "error": registry.error,
            "warnings": list(registry.warnings)}


def _list_command(as_json: bool) -> int:
    ctx = Context()
    registry = _current_registry(ctx=ctx)
    rows = _status_from_registry(registry, None, ctx)
    try:
        unreferenced = _unreferenced_credentials(registry, ctx)
    except Exception:  # noqa: BLE001
        unreferenced = []
    if as_json:
        print(json.dumps({"registry": _registry_json(registry), "accounts": rows,
                          "unreferenced_credentials": unreferenced}, ensure_ascii=False))
        return 1 if registry.error else 0
    if registry.error:
        print(f"❌ subscriptions.json: {registry.error}; showing enrolled and discovered accounts")
    for warning in registry.warnings:
        print(f"⚠️ {warning}")
    for row in rows:
        active = "unknown" if row["active"] is None else "active" if row["active"] else "not active"
        kinds = ",".join(dict.fromkeys(c["kind"] for c in row["credentials"]))
        plan = f" · {row['plan']}" if row["plan"] else ""
        enabled = "enabled" if row["enabled"] else "disabled"
        print(f"{row['id']} · {row['title']}{plan} · {enabled} · {row['origin']} · {active} · {kinds}")
    for credential in unreferenced:
        print(f"unreferenced {credential['provider']} · {credential['id']} · {credential['label'] or 'saved credential'}")
        print(f"  {credential['entry']}")
    return 1 if registry.error else 0


def _enrolment_problems() -> tuple[list[str], list[str]]:
    problems, notes = [], []
    try:
        from claude_headless import accounts as native
        labels = native.account_labels()
        notes.append(f"Claude enrolment: {len(labels)} account(s)")
    except Exception as exc:  # noqa: BLE001
        problems.append(f"Claude enrolment is invalid: {_clean_text(exc) or type(exc).__name__}")
    try:
        import chatgpt_accounts
        registry = chatgpt_accounts.load_registry()
        notes.append("ChatGPT enrolment: legacy default (unverified)" if registry is None
                     else f"ChatGPT enrolment: {len(registry)} account(s)")
    except Exception as exc:  # noqa: BLE001
        problems.append(f"ChatGPT enrolment is invalid: {_clean_text(exc) or type(exc).__name__}")
    return problems, notes


# @beacon[
#   id=oc-subscriptions@enroll_neon,
#   slice_labels=opc-basic,opc-neon-usage,
#   kind=ast,
#   comment=Enroll a Neon operator label and optional public identity in the existing private subscription registry, preserving other accounts and leaving native authentication unchanged.,
# ]
def enroll_neon(ref: str, identity: str | None = None) -> dict:
    """Write metadata only; neither sign in nor read quota or credentials."""
    provider, _, label = ref.partition(":")
    if provider != "neon" or not LABEL_RE.fullmatch(label) or label in ("host", "unattributed"):
        raise RegistryError("enroll takes neon:LABEL; host and unattributed are diagnostic identifiers")
    identity = identity.strip().lower() if identity else None
    where = registry_path()
    import oc_usage_api
    with oc_usage_api._locked(where):
        rows, exists = _validate_file(where)
        if identity and any(a.provider == "neon" and a.label != label and
                            a.credentials[0].get("id") == identity for a in rows):
            raise RegistryError("that public identity is already enrolled under another label")
        raw = json.loads(where.read_text()) if exists else {"schemaVersion": 1, "accounts": []}
        entry = next((a for a in raw["accounts"] if a["provider"] == "neon" and a["label"] == label), None)
        if entry is None:
            entry = {"provider": "neon", "label": label}
            raw["accounts"].append(entry)
        entry["credentials"] = [{"kind": "local", "id": identity}]
        oc_usage_api._save(where, raw)
    return {"ok": True, "id": ref, "identity": identity, "native_authentication_changed": False}


def neon_declaration() -> dict | None:
    """The one current operator declaration in the existing registry, not native identity proof."""
    try:
        rows, _ = _validate_file(registry_path())
    except RegistryError:
        return None
    selected = [row for row in rows if row.provider == "neon" and row.enabled and row.settings.get("selected_at")]
    row = max(selected, key=lambda item: item.settings["selected_at"]) if selected else None
    return ({"kind": "operator_declared", "label": row.label, "identity": row.credentials[0].get("id"),
             "declared_at": row.settings["selected_at"]} if row else None)


# @beacon[
#   id=oc-subscriptions@declare_neon,
#   slice_labels=opc-basic,opc-neon-usage,
#   kind=ast,
#   comment=Record one explicit operator-declared current Neon label after native sign-in, with its clock; change no authentication and never retroactively attribute an earlier unknown quota observation.,
# ]
def declare_neon(ref: str, *, now=None) -> dict:
    """Persist a human declaration, not an automatic switch or an identity verification."""
    where = registry_path()
    import oc_usage_api
    with oc_usage_api._locked(where):
        rows, _ = _validate_file(where)
        item = next((row for row in rows if row.id == ref and row.provider == "neon"
                     and row.label not in ("host", "unattributed")), None)
        if item is None:
            raise RegistryError("record an enrolled Neon label after signing in through the native CLI")
        raw = json.loads(where.read_text())
        stamp = time.time() if now is None else now
        for row in raw["accounts"]:
            if row["provider"] == "neon":
                row.setdefault("settings", {}).pop("selected_at", None)
                if row["label"] == item.label:
                    row["settings"]["selected_at"] = stamp
        oc_usage_api._save(where, raw)
    return {"kind": "operator_declared", "label": item.label, "identity": item.credentials[0].get("id"),
            "declared_at": stamp}


def _check_command(as_json: bool) -> int:
    where = registry_path()
    problems: list[str] = []
    notes: list[str] = []
    registry: Registry | None = None
    try:
        registry = load(str(where))
        notes.extend(registry.warnings)
    except RegistryError as exc:
        problems.append(str(exc))
    enrolment_problems, enrolment_notes = _enrolment_problems()
    problems.extend(enrolment_problems)
    notes.extend(enrolment_notes)
    try:
        mode = stat.S_IMODE(where.stat().st_mode)
        if mode & 0o077:
            notes.append(f"{where}: mode {mode:04o} is wider than 0600 (not enforced)")
        else:
            notes.append(f"{where}: mode {mode:04o}")
    except FileNotFoundError:
        notes.append(f"{where}: absent (compatibility accounts remain available)")
    except OSError as exc:
        problems.append(f"{where}: cannot inspect mode ({type(exc).__name__})")
    valid = not problems
    if as_json:
        print(json.dumps({"valid": valid, "registry": _registry_json(registry) if registry else
                          {"source": "compat", "path": str(where), "error": problems[0] if problems else None,
                           "warnings": []},
                          "problems": problems, "notes": notes}, ensure_ascii=False))
        return 0 if valid else 1
    for problem in problems:
        print(f"❌ {problem}")
    for note in notes:
        print(f"note: {note}")
    if valid:
        print(f"OK {where}")
    return 0 if valid else 1


# @beacon[
#   id=oc-subscriptions@main,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Read normalized subscriptions, enroll Neon public metadata in the existing registry, and route explicit selection to native engines or Neon's manual sign-in instructions.,
# ]
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="oc.sh subscriptions", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("list", "check"):
        command = sub.add_parser(name)
        command.add_argument("--json", action="store_true")
    snap = sub.add_parser(
        "snapshot",
        help="print concise subscription quota JSON (use `oc.sh usage --json` for the full normalized envelope)",
        description="Print concise, actionable subscription quota JSON (disabled accounts omitted unless --all). "
                    "For the full raw normalized envelope, use `oc.sh usage --json`.",
    )
    snap.add_argument("--provider", choices=PROVIDERS, help="read only this provider")
    snap.add_argument("--refresh-only", action="store_true", help="force provider reads without renewing logins")
    snap.add_argument("--all", action="store_true", help="include disabled accounts")
    use = sub.add_parser("use")
    use.add_argument("ref")
    use.add_argument("--mode")
    use.add_argument("--json", action="store_true")
    enroll = sub.add_parser("enroll")
    enroll.add_argument("ref")
    enroll.add_argument("--identity", help="public native account identity, not a credential")
    enroll.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "list":
        return _list_command(args.json)
    if args.command == "check":
        return _check_command(args.json)
    if args.command == "snapshot":
        return _snapshot_command(args)
    if args.command == "use":
        return _use_command(args)
    if args.command == "enroll":
        try:
            result = enroll_neon(args.ref, args.identity)
        except RegistryError as error:
            parser.error(str(error))
        print(json.dumps(result) if args.json else f"Enrolled {result['id']}; native authentication is unchanged")
        return 0
    return 2


if __name__ == "__main__":
    def interrupted(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)
    raise SystemExit(main())
