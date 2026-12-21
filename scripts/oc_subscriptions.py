#!/usr/bin/env python3
"""Account registry, R16 directory-locked enroll, direct normalized readings, and switch dispatch.

The fixed ``~/.config/opencode-companion/subscriptions.json`` file holds operator-edited display
metadata, settings, and credential *references* — never credential values and never a second active-login
authority. Every read verb (``list``, ``check``, ``status``, ``snapshot``, ``read_usage``, ``read_all``)
is strictly read-only, performs zero compat discovery, synthesizes zero accounts, triggers zero renewals,
and attaches zero pace projections. ``enroll`` (R16) is the registry's sole writer, ordered by an exclusive
``fcntl.flock`` on the registry directory inode across ``os.replace``.
"""
from __future__ import annotations

import argparse
import copy
import fcntl
import hashlib
import json
import math
import os
import re
import signal
import sqlite3
import stat
import sys
import tempfile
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

import allocator_providers as _ap  # noqa: E402 - the one provider and billing catalog


def _subscription_sources() -> dict[str, str]:
    """{provider: where its meter reads from} from the one provider catalog."""
    return {provider: _ap.provider_spec(provider)["source_label"] for provider in _ap.subscription_providers()}


def _subscription_allowed_provider_data() -> dict[str, set[str]]:
    """{provider: the provider-data keys its readings may carry} from the one provider catalog."""
    return {
        provider: set(_ap.provider_spec(provider)["allowed_provider_data"])
        for provider in _ap.subscription_providers()
    }


def _subscription_switch_modes() -> dict[str, tuple[str, ...]]:
    """Switch modes supported per provider, read straight from config/allocator-providers.json."""
    modes: dict[str, tuple[str, ...]] = {}
    for provider in _ap.subscription_providers():
        spec = _ap.provider_spec(provider)
        declared = tuple(spec["capabilities"]["switch_modes"])
        if spec["switch_unsupported_reason"] is None or declared:
            modes[provider] = declared
    return modes


def _subscription_unsupported_switch_reasons() -> dict[str, str]:
    """{provider: why this build cannot switch it automatically} from the one provider catalog."""
    reasons: dict[str, str] = {}
    for provider in _ap.subscription_providers():
        reason = _ap.provider_spec(provider)["switch_unsupported_reason"]
        if reason is not None:
            reasons[provider] = reason
    return reasons


PROVIDERS = _ap.subscription_providers()
SOURCE = _subscription_sources()
ALLOWED_PROVIDER_DATA = _subscription_allowed_provider_data()
SWITCH_MODES = _subscription_switch_modes()
UNSUPPORTED_SWITCH_REASONS = _subscription_unsupported_switch_reasons()
LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
PROVIDER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
STATUSES = {"disabled", "auth_needed", "rate_limited", "ok", "not_known"}
DEFAULT_REGISTRY = "~/.config/opencode-companion/subscriptions.json"
ACCOUNT_FIELDS = {"provider", "label", "enabled", "plan", "credentials", "settings"}
TOP_FIELDS = {"$schema", "schemaVersion", "accounts"}
PROVIDER_ALLOWED_SETTINGS: dict[str, dict[str, Any]] = {
    "kimi": {"region": "global"},
    "openrouter": {"warn_below_usd": 50},
    "ledger": {"providers": None},
}


class RegistryError(ValueError):
    """Bad registry input, account reference, schema violation, or switch mode."""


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


@dataclass
class Context:
    """One top-level call's clock and memoized secret-free native lookups."""

    now: float = field(default_factory=time.time)
    store: Any = field(default=None, repr=False, compare=False)
    room: Any = field(default=None, repr=False, compare=False)
    chatgpt_path: str | Path | None = field(default=None, repr=False, compare=False)
    neon_login_path: str | Path | None = field(default=None, repr=False, compare=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)
    _integrations: list[dict] | None = field(default=None, init=False, repr=False, compare=False)
    _integrations_error: Exception | None = field(default=None, init=False, repr=False, compare=False)
    _integrations_read: bool = field(default=False, init=False, repr=False, compare=False)
    _claude_selection: dict[str, Any] | None = field(default=None, init=False, repr=False, compare=False)
    _claude_selection_read: bool = field(default=False, init=False, repr=False, compare=False)
    _neon_gate: dict[str, Any] | None = field(default=None, init=False, repr=False, compare=False)
    _neon_gate_read: bool = field(default=False, init=False, repr=False, compare=False)
    _neon_login: dict[str, Any] | None = field(default=None, init=False, repr=False, compare=False)
    _neon_login_read: bool = field(default=False, init=False, repr=False, compare=False)
    _chatgpt_registry: Any = field(default=None, init=False, repr=False, compare=False)
    _chatgpt_registry_error: Exception | None = field(default=None, init=False, repr=False, compare=False)
    _chatgpt_registry_read: bool = field(default=False, init=False, repr=False, compare=False)

    def integrations(self) -> list[dict]:
        """Read OpenCode's public /api/integration once; never /api/credential."""
        with self._lock:
            if self._integrations_read:
                if self._integrations_error is not None:
                    raise self._integrations_error
                return copy.deepcopy(self._integrations or [])
            self._integrations_read = True
            try:
                import oc_client

                value = oc_client.oc_get("/api/integration")
                if not isinstance(value, list):
                    raise RuntimeError("OpenCode returned an unexpected integration list")
                self._integrations = value
            except Exception as exc:  # noqa: BLE001 - callers surface named failure
                self._integrations_error = exc
                raise
            return copy.deepcopy(self._integrations)

    def _read_room_once(self, reader_fn: Callable[[Any], dict[str, Any]]) -> dict[str, Any]:
        """Execute one read-only Room query using injected room/store or read-only default store."""
        from engine.room import Room
        from engine.store import StaleBuildError, Store, StoreError

        if self.room is not None:
            return reader_fn(self.room)
        if self.store is not None:
            return reader_fn(Room.over(self.store))
        try:
            opened = Store.reader(raise_on_stale=True)
        except (StoreError, StaleBuildError, OSError, sqlite3.Error) as exc:
            return {"ok": False, "code": type(exc).__name__, "message": str(exc)}
        try:
            return reader_fn(Room.over(opened))
        finally:
            opened.close()

    def claude_selection(self) -> dict[str, Any]:
        """Read Claude's singleton login_selection strictly via Room.login_selection()."""
        with self._lock:
            if self._claude_selection_read:
                return copy.deepcopy(self._claude_selection or {})
            self._claude_selection_read = True
            ans = self._read_room_once(lambda r: r.login_selection())
            if not ans.get("ok"):
                self._claude_selection = {
                    "status": "not_known",
                    "data": None,
                    "error": f"{ans.get('code')}: {ans.get('message')}" if ans.get("message") else str(ans.get("code")),
                }
            elif ans.get("data") is None:
                self._claude_selection = {"status": "not_recorded", "data": None, "error": None}
            else:
                self._claude_selection = {"status": "ok", "data": dict(ans["data"]), "error": None}
            return copy.deepcopy(self._claude_selection)

    def neon_gate(self) -> dict[str, Any]:
        """Read H2's singleton neon_gate row strictly via read-only Room.neon_gate()."""
        with self._lock:
            if self._neon_gate_read:
                return copy.deepcopy(self._neon_gate or {})
            self._neon_gate_read = True
            ans = self._read_room_once(lambda r: r.neon_gate())
            if not ans.get("ok"):
                self._neon_gate = {
                    "status": "not_known",
                    "data": None,
                    "error": f"{ans.get('code')}: {ans.get('message')}" if ans.get("message") else str(ans.get("code")),
                }
            elif ans.get("data") is None:
                self._neon_gate = {"status": "not_recorded", "data": None, "error": None}
            else:
                self._neon_gate = {"status": "ok", "data": dict(ans["data"]), "error": None}
            return copy.deepcopy(self._neon_gate)

    def neon_login(self) -> dict[str, Any]:
        """Read Antigravity's native login file once at the act (never a declaration fallback)."""
        with self._lock:
            if self._neon_login_read:
                return copy.deepcopy(self._neon_login or {})
            self._neon_login_read = True
            from claude_headless import antigravity

            info = antigravity.login_account(login_path=self.neon_login_path)
            self._neon_login = dict(info) if isinstance(info, dict) else {
                "identity": None,
                "status": "not known",
                "reason": "unexpected_login_account_shape",
            }
            return copy.deepcopy(self._neon_login)

    def chatgpt_registry(self) -> dict[str, Any]:
        import chatgpt_accounts

        with self._lock:
            if self._chatgpt_registry_read:
                if self._chatgpt_registry_error is not None:
                    raise self._chatgpt_registry_error
                return self._chatgpt_registry
            self._chatgpt_registry_read = True
            try:
                self._chatgpt_registry = chatgpt_accounts.load_registry(self.chatgpt_path)
            except Exception as exc:  # noqa: BLE001 - propagate RegistryError loudly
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
    active: Callable[[list[Account], Context], dict[str, bool | None]]
    read_raw: Callable[[Account, Context], dict]
    normalize: Callable[[Account, dict, Context], dict]
    capabilities: Callable[[Account | None, dict | None], dict]


@dataclass(frozen=True)
class Registry:
    accounts: list[Account]
    source: str
    path: str
    error: str | None
    warnings: list[str]


def registry_path(path: str | Path | None = None) -> Path:
    """Fixed default path ~/.config/opencode-companion/subscriptions.json (explicit path for tests only)."""
    return Path(path if path is not None else DEFAULT_REGISTRY).expanduser()


def _account_error(path: Path, index: int, account_id: str, field_name: str, detail: str) -> RegistryError:
    return RegistryError(f"{path}: account[{index}] ({account_id}) {field_name}: {detail}")


def _validate_raw(raw: Any, path: Path) -> list[Account]:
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
            raise _account_error(
                path, index, account_id, "provider",
                f"unknown provider {provider!r}; built-in: {', '.join(PROVIDERS)}",
            )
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
            raise _account_error(
                path, index, account_id, "credentials",
                f"{adapter.credential_kind} accounts take exactly one reference",
            )
        clean_refs = []
        for ref_index, ref in enumerate(refs):
            where = f"credentials[{ref_index}]"
            if not isinstance(ref, dict):
                raise _account_error(path, index, account_id, where, "must be an object")
            kind = ref.get("kind")
            if kind != adapter.credential_kind:
                raise _account_error(
                    path, index, account_id, where + ".kind",
                    f"{provider} allows only {adapter.credential_kind!r}",
                )
            allowed = (
                {"kind"} if kind in ("enrolled", "ledger", "vela")
                else {"kind", "id"} if kind == "local"
                else {"kind", "integration", "id", "name"}
            )
            extra = sorted(set(ref) - allowed)
            if extra:
                raise _account_error(path, index, account_id, where, f"unknown field(s): {', '.join(extra)}")
            clean = dict(ref)
            if kind == "local":
                identity = ref.get("id")
                if identity is not None and (not isinstance(identity, str) or not identity.strip()):
                    raise _account_error(path, index, account_id, where + ".id", "must be public identity text or null")
                if provider == "neon" and label in ("host", "unattributed") and identity is not None:
                    raise _account_error(
                        path, index, account_id, where + ".id",
                        "that identifier names diagnostic evidence, not a login",
                    )
                clean["id"] = identity.strip().lower() if identity else None
                if identity:
                    key = f"{provider}:{clean['id']}"
                    if key in credential_owners:
                        raise _account_error(path, index, account_id, where + ".id", "identity is already enrolled")
                    credential_owners[key] = account_id
            if kind == "opencode":
                if ref.get("integration") != adapter.integration:
                    raise _account_error(
                        path, index, account_id, where + ".integration",
                        f"must be {adapter.integration!r}",
                    )
                credential_id = ref.get("id")
                if credential_id is not None and (not isinstance(credential_id, str) or not credential_id):
                    raise _account_error(path, index, account_id, where + ".id", "must be a non-empty string or null")
                name = ref.get("name")
                if name is not None and (not isinstance(name, str) or len(name) > 32):
                    raise _account_error(
                        path, index, account_id, where + ".name",
                        "must be a string of at most 32 characters",
                    )
                clean["id"] = credential_id
                if credential_id is None:
                    if adapter.integration in null_integrations:
                        raise _account_error(
                            path, index, account_id, where + ".id",
                            f"two null references for integration {adapter.integration}",
                        )
                    null_integrations.add(adapter.integration)
                else:
                    owner = credential_owners.get(credential_id)
                    if owner is not None and owner != account_id:
                        raise _account_error(
                            path, index, account_id, where + ".id",
                            f"credential is already used by {owner}",
                        )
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
                raise _account_error(
                    path, index, account_id, "settings.warn_below_usd",
                    "must be a number greater than or equal to 0",
                )
        if provider == "kimi" and "region" in settings and settings["region"] not in ("global", "cn"):
            raise _account_error(path, index, account_id, "settings.region", "must be 'global' or 'cn'")
        if provider == "ledger":
            detail = _ledger_settings_error(settings)
            if detail:
                raise _account_error(path, index, account_id, "settings", detail)
        result.append(Account(
            provider, label, account_id, enabled, plan, tuple(clean_refs),
            {**adapter.settings, **settings}, "file",
        ))
    return result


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
    return _validate_raw(raw, path), True


def _ledger_settings_error(settings: dict) -> str | None:
    """Validate ledger settings: only settings.providers is permitted (zero allowance synthesis)."""
    extra = sorted(set(settings) - {"providers"})
    if extra:
        return f"unknown ledger setting(s): {', '.join(extra)}; only 'providers' is allowed"
    providers = settings.get("providers")
    if not isinstance(providers, list) or not providers or not all(
        isinstance(p, str) and PROVIDER_ID_RE.fullmatch(p) for p in providers
    ):
        return "providers must be a non-empty array of OpenCode provider ids"
    return None


def _neon_identity_hash(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    if "@" in cleaned:
        return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:16]
    if len(cleaned) == 16 and all(ch in "0123456789abcdef" for ch in cleaned):
        return cleaned
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:16]


def _active_neon(rows: list[Account], ctx: Context) -> dict[str, bool | None]:
    """Match Neon accounts strictly against Antigravity's native login file (zero declaration fallback)."""
    login_info = ctx.neon_login()
    current_id = login_info.get("identity") if login_info.get("status") == "known" else None
    if not isinstance(current_id, str) or not current_id:
        return {a.id: None for a in rows}
    result: dict[str, bool | None] = {}
    for item in rows:
        cred_id = (item.credentials[0] or {}).get("id") if item.credentials else None
        acct_id = _neon_identity_hash(cred_id) if cred_id else None
        result[item.id] = None if acct_id is None else (acct_id == current_id)
    return result


def _current_registry(path: str | Path | None = None) -> Registry:
    """Read and validate subscriptions.json; absent -> no_registry, malformed -> RegistryError (never swallowed)."""
    where = registry_path(path)
    file_accounts, exists = _validate_file(where)
    if not exists:
        return Registry([], "no_registry", str(where), None, [])
    return Registry(file_accounts, "file", str(where), None, [])


# @beacon[
#   id=oc-subscriptions@load,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Load and validate the fixed subscriptions.json registry with zero compat discovery and zero synthetic accounts: returns source='file' when present, source='no_registry' when absent, and raises RegistryError loudly when malformed.,
# ]
def load(path: str | Path | None = None) -> Registry:
    """Load the registry strictly from disk; absent -> source='no_registry', malformed -> RegistryError."""
    return _current_registry(path)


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
#   comment=Return declared registry accounts in file order; absent registry returns [] (no synthetic accounts) and malformed registry raises RegistryError loudly.,
# ]
def accounts(provider: str | None = None, *, include_disabled: bool = True, path: str | Path | None = None) -> list[Account]:
    if provider is not None and provider not in ADAPTERS:
        raise RegistryError(f"unknown provider {provider!r}; built-in: {', '.join(PROVIDERS)}")
    return [
        a for a in _current_registry(path).accounts
        if (provider is None or a.provider == provider) and (include_disabled or a.enabled)
    ]


def account(ref: str, *, path: str | Path | None = None) -> Account:
    return _resolve_account(_current_registry(path), ref)


def _active_claude(rows: list[Account], ctx: Context) -> dict[str, bool | None]:
    sel = ctx.claude_selection()
    data = sel.get("data") if sel.get("status") == "ok" else None
    selected = data.get("label") if isinstance(data, dict) else None
    return {a.id: (None if selected is None else a.label == selected) for a in rows}


def _active_chatgpt(rows: list[Account], ctx: Context) -> dict[str, bool | None]:
    registry = ctx.chatgpt_registry()
    integrations = ctx.integrations()
    native = next((i for i in integrations if isinstance(i, dict) and i.get("id") == "openai"), None)
    connections = (native or {}).get("connections") or []
    first = connections[0] if connections else {}
    active_id = first.get("id") if isinstance(first, dict) and first.get("type") == "credential" else None
    answer: dict[str, bool | None] = {}
    for account_row in rows:
        enrolled = registry.get(account_row.label)
        credential_id = enrolled.credential_id if enrolled is not None else None
        answer[account_row.id] = None if active_id is None or credential_id is None else (credential_id == active_id)
    return answer


def _active_opencode(rows: list[Account], ctx: Context, provider: str) -> dict[str, bool | None]:
    """Compare declared OpenCode credential IDs against live GET /api/integration; never swallow or default id=None to True."""
    integration = ADAPTERS[provider].integration
    native = next(
        (i for i in ctx.integrations() if isinstance(i, dict) and i.get("id") == integration),
        None,
    )
    connections = (native or {}).get("connections") or []
    first = connections[0] if connections else {}
    active_id = first.get("id") if isinstance(first, dict) and first.get("type") == "credential" else None
    answer: dict[str, bool | None] = {}
    for account_row in rows:
        credential_id = account_row.credentials[0].get("id")
        if credential_id is None or active_id is None:
            answer[account_row.id] = None
        else:
            answer[account_row.id] = credential_id == active_id
    return answer


def _engine_answers(ctx: Context) -> dict[str, Any]:
    """Read each engine's own live answer directly at the act, naming every failure explicitly."""
    engines: dict[str, Any] = {}
    # OpenCode live integrations
    try:
        integrations = ctx.integrations()
        saved: dict[str, dict[str, Any]] = {}
        for row in integrations:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                continue
            conns = row.get("connections") or []
            cred_ids = [
                c["id"] for c in conns
                if isinstance(c, dict) and c.get("type") == "credential" and isinstance(c.get("id"), str)
            ]
            first = conns[0] if conns else None
            active_id = first["id"] if isinstance(first, dict) and first.get("type") == "credential" else None
            saved[row["id"]] = {"active_credential_id": active_id, "credential_ids": cred_ids}
        engines["opencode"] = {"status": "ok", "integrations": saved, "error": None}
    except Exception as exc:  # noqa: BLE001 - expose error type cleanly without secrets
        engines["opencode"] = {"status": "not_known", "integrations": {}, "error": type(exc).__name__}

    # ChatGPT registry
    try:
        cg = ctx.chatgpt_registry()
        engines["chatgpt"] = {
            "status": "ok",
            "accounts": [
                {"label": a.label, "opencode_credential_id": a.credential_id, "auth_present": a.auth_path.is_file()}
                for a in cg.values()
            ],
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001 - expose RegistryError text loudly
        engines["chatgpt"] = {"status": "not_known", "accounts": [], "error": _clean_text(exc) or type(exc).__name__}

    # Claude Room.login_selection
    engines["claude"] = ctx.claude_selection()

    # Neon native login file + read-only H2 Room.neon_gate
    engines["neon"] = {
        "login": ctx.neon_login(),
        "gate": ctx.neon_gate(),
    }
    return engines


def _status_from_registry(registry: Registry, ref: str | None, ctx: Context) -> list[dict]:
    rows = [_resolve_account(registry, ref)] if ref is not None else list(registry.accounts)
    active: dict[str, bool | None] = {}
    active_errors: dict[str, str] = {}
    for provider in PROVIDERS:
        group = [a for a in rows if a.provider == provider]
        if not group:
            continue
        try:
            active.update(ADAPTERS[provider].active(group, ctx))
        except Exception as exc:  # noqa: BLE001 - record named active_error per account instead of silent swallow
            active.update({a.id: None for a in group})
            err = _clean_text(exc) or type(exc).__name__
            for a in group:
                active_errors[a.id] = err
    result = []
    for item in rows:
        adapter = ADAPTERS[item.provider]
        entry: dict[str, Any] = {
            "id": item.id,
            "provider": item.provider,
            "label": item.label,
            "title": adapter.title,
            "enabled": item.enabled,
            "plan": item.plan,
            "origin": item.origin,
            "active": active.get(item.id),
            "credentials": [
                {"kind": r.get("kind"), "integration": r.get("integration"), "id": r.get("id"), "name": r.get("name")}
                for r in item.credentials
            ],
            "capabilities": adapter.capabilities(item, None),
        }
        if item.id in active_errors:
            entry["active_error"] = active_errors[item.id]
        result.append(entry)
    return result


# @beacon[
#   id=oc-subscriptions@status,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=List declared account status and capabilities with live engine active bindings (Claude Room.login_selection, Neon native login file + Room.neon_gate, OpenCode GET /api/integration); performs zero quota reads and zero writes.,
# ]
def status(ref: str | None = None, *, path: str | Path | None = None, ctx: Context | None = None) -> list[dict]:
    return _status_from_registry(_current_registry(path), ref, ctx or Context())


def _slug(value: Any) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(value or "main").lower()).strip("-")
    return (slug or "main")[:32].strip("-") or "main"


# @beacon[
#   id=oc-subscriptions@billing_account,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Exact-credential-only mapping from (integration, credential_id) to its declared registry account id; zero follow-active id=None fallback and zero provider-wide ledger fallback, propagating RegistryError loudly.,
# ]
def billing_account(
    integration: str,
    credential_id: str | None,
    path: str | Path | None = None,
    *,
    chatgpt_path: str | Path | None = None,
) -> str | None:
    """Return the exact registry account ID bound to `(integration, credential_id)`, else None.

    Never falls back to follow-active (`id is None`) entries or provider-wide ledger accounts.
    Malformed registries raise RegistryError (or chatgpt_accounts.RegistryError) loudly.
    """
    if not isinstance(credential_id, str) or not credential_id:
        return None
    if integration == "openai":
        import chatgpt_accounts

        registry = chatgpt_accounts.load_registry(chatgpt_path)
        label = next((a.label for a in registry.values() if a.credential_id == credential_id), None)
        return f"chatgpt:{label}" if label else None
    file_accounts, _ = _validate_file(registry_path(path))
    routed = [
        a for a in file_accounts
        if ADAPTERS[a.provider].credential_kind == "opencode"
        and ADAPTERS[a.provider].integration == integration
    ]
    exact = next((a for a in routed if any(ref.get("id") == credential_id for ref in a.credentials)), None)
    return exact.id if exact is not None else None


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
    result = {
        "id": _clean_text(row.get("id") or _slug(label)) or "window",
        "label": label,
        "kind": kind,
        "seconds": seconds,
        "unit": unit,
        "used": used,
        "limit": limit,
        "remaining": remaining,
        "percent_used": percent,
        "percent_resolution": _num(row.get("percent_resolution")),
        "resets_at": reset,
        "reset_semantics": semantics,
        "scope": scope,
        "model": _clean_text(row.get("model")) if row.get("model") is not None else None,
    }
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
    return {
        "id": _clean_text(row.get("id") or "credits") or "credits",
        "label": _clean_text(row.get("label") or row.get("id") or "credit") or "credit",
        "kind": row.get("kind") if row.get("kind") in {"prepaid", "spend_cap", "wallet", "key_limit"} else "prepaid",
        "scope": "key" if row.get("scope") == "key" else "account",
        "currency": _clean_text(row.get("currency")) if row.get("currency") is not None else None,
        "total": total,
        "used": used,
        "remaining": remaining,
        "period": period,
        "resets_at": _epoch(row.get("resets_at")),
        "reset_semantics": semantics,
        "enabled": _bool(row.get("enabled")),
        "warn_below": warn,
        "low": low,
    }


def _normalize_banked(rows: Any) -> list[dict] | None:
    if rows is None or not isinstance(rows, list):
        return None
    result = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        count = row.get("count", 1)
        result.append({
            "count": count if type(count) is int else 1,
            "clears": [str(c) for c in row.get("clears") or [] if isinstance(c, str)],
            "expires_at": _epoch(row.get("expires_at")),
            "granted_at": _epoch(row.get("granted_at")),
            "title": _clean_text(row.get("title")) if row.get("title") is not None else None,
            "usable_now": _bool(row.get("usable_now")),
            "paused": _bool(row.get("paused")),
        })
    return sorted(result, key=lambda r: r["expires_at"] if r["expires_at"] is not None else float("inf"))


# @beacon[
#   id=oc-subscriptions@static_capabilities,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Declare account coverage straight from config/allocator-providers.json with zero compensating renew or Neon switch_modes overrides, adjusting only dynamic at_limit and ledger model_families.,
# ]
def _static_capabilities(provider: str, account: Account | None, raw: dict | None = None) -> dict:
    spec = _ap.provider_spec(provider)
    base = copy.deepcopy(spec["capabilities"])
    if provider == "claude":
        extra = (raw or {}).get("extra_usage") if isinstance(raw, dict) else None
        enabled = isinstance(extra, dict) and extra.get("is_enabled") is True and extra.get("spend_limit_reached") is not True
        base["at_limit"] = (
            "unknown"
            if not isinstance(extra, dict)
            or (isinstance(raw, dict) and raw.get("ok") is True and extra.get("is_enabled") is None)
            else "extra_usage" if enabled else "stop"
        )
        return base
    if provider == "ledger":
        settings = account.settings if account is not None else {}
        base["concurrency_limit"] = None
        base["model_families"] = [f"{name}/" for name in settings.get("providers") or []]
        return base
    if provider == "ollama":
        balances = (raw or {}).get("balances") if isinstance(raw, dict) else None
        wallet = any(isinstance(row, dict) and row.get("enabled") is True for row in balances or [])
        base["at_limit"] = "extra_usage" if wallet else "stop"
        return base
    if provider == "opendesign":
        balances = (raw or {}).get("balances") if isinstance(raw, dict) else []
        wallet = any(isinstance(row, dict) and row.get("enabled") is True for row in balances or [])
        base["at_limit"] = "extra_usage" if wallet else "unknown"
        return base
    if provider == "kimi" and isinstance(raw, dict):
        wallet = next((b for b in raw.get("balances") or [] if isinstance(b, dict) and b.get("id") == "wallet"), None)
        if wallet and wallet.get("enabled") is True:
            base["at_limit"] = "extra_usage"
    return base


# @beacon[
#   id=oc-subscriptions@conform,
#   slice_labels=opc-basic,opc-neon-usage,opc-provider-billing,
#   kind=ast,
#   comment=Conform one direct provider reading to the normalized envelope, keeping only allowlisted provider_data keys and never inventing quota or retry timestamps.,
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
        elif reading.get("ok") is True:
            status = "ok"
        else:
            status = "not_known"
    if status not in STATUSES:
        status = "not_known"
    raw_account = reading.get("account") if isinstance(reading.get("account"), dict) else {}
    observed = _epoch(reading.get("observed_at"))
    age = _num(reading.get("age_seconds"))
    if age is None and observed is not None and _number(reading.get("_now")):
        age = max(0.0, reading["_now"] - observed)
    provider_data = reading.get("provider_data") if isinstance(reading.get("provider_data"), dict) else {}
    allowed = ALLOWED_PROVIDER_DATA[account.provider]
    models = reading.get("models") if isinstance(reading.get("models"), dict) else None
    clean_models = None if models is None else {
        str(name): {
            "available": _bool((value or {}).get("available")),
            "available_at": _epoch((value or {}).get("available_at")),
        }
        for name, value in models.items() if isinstance(value, dict)
    }
    notes = [_clean_text(n) for n in reading.get("notes") or [] if isinstance(n, str)]
    if isinstance(reading.get("note"), str) and reading["note"] not in notes:
        notes.append(_clean_text(reading["note"]))
    return {
        "schemaVersion": 1,
        "id": account.id,
        "provider": account.provider,
        "account": {
            "label": account.label,
            "identity": raw_account.get("identity"),
            "active": _bool(raw_account.get("active")),
            "binding": _clean_text(raw_account.get("binding") or reading.get("binding") or "configured account"),
            "plan": account.plan or reading.get("plan") or reading.get("plan_type"),
            "origin": account.origin,
        },
        "ok": status == "ok",
        "status": status,
        "source": _clean_text(reading.get("source") or SOURCE[account.provider]) or SOURCE[account.provider],
        "observed_at": observed,
        "age_seconds": age,
        "error": _clean_text(reading.get("error")),
        "windows": [w for w in (_normalize_window(row) for row in reading.get("windows") or []) if w],
        "balances": [b for b in (_normalize_balance(row) for row in reading.get("balances") or []) if b],
        "banked_resets": _normalize_banked(reading.get("banked_resets")),
        "models": clean_models,
        "capabilities": _static_capabilities(account.provider, account, reading),
        "provider_data": {k: copy.deepcopy(v) for k, v in provider_data.items() if k in allowed},
        "notes": [n for n in notes if n],
    }


def _expire_windows(reading: dict, now: float) -> None:
    observed = reading.get("observed_at")
    for window in reading["windows"]:
        reset = window.get("resets_at")
        if reset is not None and reset <= now and (observed is None or observed < reset):
            window.update(used=None, remaining=None, percent_used=None)


def _claude_window(row: Any) -> dict | None:
    if not isinstance(row, dict):
        return None
    from allocator_providers import normalize_window_identity

    kind = row.get("kind")
    meta = normalize_window_identity("claude", row)
    window_id = meta["id"]
    label = _clean_text(meta["label"]) or window_id
    percent = _num(row.get("percent"))
    result = {
        "id": window_id,
        "label": label,
        "kind": meta["kind"],
        "seconds": meta["seconds"],
        "unit": "percent",
        "used": percent,
        "limit": 100 if percent is not None else None,
        "remaining": round(100 - percent, 2) if percent is not None else None,
        "percent_used": percent,
        "percent_resolution": None,
        "resets_at": row.get("resets_at"),
        "reset_semantics": "timestamp" if _epoch(row.get("resets_at")) is not None else "unknown",
        "scope": meta["scope"],
        "model": meta["model"],
    }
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
        rows.append({
            "id": "extra_usage",
            "label": "extra usage (monthly spend cap)",
            "kind": "spend_cap",
            "scope": "account",
            "currency": extra.get("currency"),
            "total": cap,
            "used": used,
            "remaining": remaining,
            "period": "monthly",
            "resets_at": None,
            "reset_semantics": "unknown",
            "enabled": _bool(extra.get("is_enabled")),
            "warn_below": None,
            "low": None,
        })
        prepaid = extra.get("prepaid_balance")
        if isinstance(prepaid, dict):
            rows.append({
                "id": "prepaid",
                "label": "prepaid balance",
                "kind": "prepaid",
                "scope": "account",
                "currency": prepaid.get("currency"),
                "total": None,
                "used": None,
                "remaining": _minor(prepaid),
                "period": "lifetime",
                "resets_at": None,
                "reset_semantics": "unknown",
                "enabled": None,
                "warn_below": None,
                "low": None,
            })
    return rows


# @beacon[
#   id=oc-subscriptions@normalize_claude,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Normalize direct Claude usage readings without invented binding claims or fabricated retry_at timestamps.,
# ]
def normalize_claude(account: Account, raw: dict, ctx: Context) -> dict:
    """Normalize a direct Claude reading without fabricating binding claims or retry_at."""
    transformed = dict(raw)
    not_enrolled = (
        raw.get("not_enrolled") is True
        or raw.get("enrollment_status") == "not_enrolled"
        or raw.get("status") == "not_enrolled"
    )
    if raw.get("status") == "disabled":
        status = "disabled"
    elif (
        raw.get("needs_login") is True
        or not_enrolled
        or (raw.get("local_auth_error") is True and raw.get("needs_login") is not False)
    ):
        status = "auth_needed"
    elif raw.get("rate_limited") is True:
        status = "rate_limited"
    elif raw.get("ok") is True:
        status = "ok"
    else:
        status = "not_known"
    error = raw.get("error")
    if status == "auth_needed" and error and not raw.get("login_hint_added"):
        command = (
            f"enroll {account.label} --email EMAIL"
            if not_enrolled and "login" not in raw
            else f"login {account.label}"
        )
        if f"oc.sh claude_accounts {command}" not in str(error):
            error = f"{error}; run oc.sh claude_accounts {command}"
    stamp = raw.get("account") if isinstance(raw.get("account"), dict) else {}
    extra = raw.get("extra_usage") if isinstance(raw.get("extra_usage"), dict) else {}
    transformed.update({
        "status": status,
        "error": error,
        "source": raw.get("source") or SOURCE["claude"],
        "account": {
            **stamp,
            "identity": stamp.get("identity"),
            "binding": stamp.get("binding") or raw.get("binding") or "configured Claude account",
        },
        "windows": [_claude_window(row) for row in raw.get("windows") or []],
        "balances": _claude_balances(raw),
        "banked_resets": raw.get("reset_credits"),
        "capabilities": _static_capabilities("claude", account, raw),
        "provider_data": {
            "opus_separate": raw.get("opus_separate"),
            "extra_usage": copy.deepcopy(extra),
            "needs_login": raw.get("needs_login"),
            **{k: raw[k] for k in ("login", "credential_binding", "native_quota", "native_overage") if isinstance(raw.get(k), dict)},
            "account_stamp": {"label": stamp.get("label"), "identity": stamp.get("identity")},
        },
        "_now": ctx.now,
    })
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
    return {
        "id": meta["id"],
        "label": _clean_text(meta["label"]) or meta["id"],
        "kind": meta["kind"],
        "seconds": meta["seconds"],
        "unit": "percent",
        "used": percent,
        "limit": 100 if percent is not None else None,
        "remaining": round(100 - percent, 2) if percent is not None else None,
        "percent_used": percent,
        "percent_resolution": None,
        "resets_at": row.get("resets_at"),
        "reset_semantics": "timestamp",
        "scope": meta["scope"],
        "model": meta["model"],
    }


def _quota_state(raw: dict) -> str:
    """Classify ChatGPT quota binding strictly by structured fields (zero prose parsing)."""
    stamp = raw.get("account") if isinstance(raw.get("account"), dict) else {}
    explicit = stamp.get("quota_state") or raw.get("quota_state")
    if explicit in ("mapped", "unmapped", "invalid", "unknown", "not_known"):
        return explicit
    if raw.get("error_kind") == "registry_invalid" or stamp.get("error_kind") == "registry_invalid":
        return "invalid"
    if stamp.get("label") and stamp.get("opencode_credential_id"):
        return "mapped"
    if stamp.get("label"):
        return "unmapped"
    return "not_known"


# @beacon[
#   id=oc-subscriptions@normalize_chatgpt,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Normalize direct ChatGPT Codex usage readings using structured fields only without prose parsing, Codex paths, or cache keys.,
# ]
def normalize_chatgpt(account: Account, raw: dict, ctx: Context) -> dict:
    from allocator_providers import is_auth_error_code

    error_code = raw.get("error_code")
    http_status = raw.get("http_status")
    auth = (
        raw.get("needs_login") is True
        or is_auth_error_code("openai", error_code)
        or http_status == 401
    )
    unenrolled = raw.get("unenrolled") is True
    if auth or unenrolled:
        status = "auth_needed"
    elif raw.get("rate_limited") is True:
        status = "rate_limited"
    elif raw.get("ok") is True:
        status = "ok"
    else:
        status = "not_known"
    error = raw.get("error")
    if unenrolled and error:
        error = f"{error}; run CODEX_HOME=<home> codex login and bind the login in chatgpt-accounts.json"
    stamp = raw.get("account") if isinstance(raw.get("account"), dict) else {}
    transformed = dict(raw)
    transformed.update({
        "status": status,
        "error": error,
        "source": SOURCE["chatgpt"],
        "account": {
            "label": stamp.get("label"),
            "identity": stamp.get("opencode_credential_id"),
            "active": stamp.get("active"),
            "binding": stamp.get("binding") or "configured ChatGPT account",
        },
        "windows": [_chatgpt_window(row) for row in raw.get("windows") or []],
        "balances": [],
        "banked_resets": raw.get("reset_credits"),
        "capabilities": _static_capabilities("chatgpt", account, raw),
        "provider_data": {
            "plan_type": raw.get("plan"),
            "limit_reached": raw.get("limit_reached"),
            "token_expires_at": raw.get("token_expires_at"),
            "quota_state": _quota_state(raw),
            "account_stamp": {
                "label": stamp.get("label"),
                "opencode_credential_id": stamp.get("opencode_credential_id"),
                "active_credential_id": stamp.get("active_credential_id"),
                "active_credential_label": stamp.get("active_credential_label"),
                "active_label": stamp.get("active_label"),
            },
        },
        "_now": ctx.now,
    })
    result = conform(transformed, account)
    if result["banked_resets"] is not None:
        for grant in result["banked_resets"]:
            grant["count"] = 1
            grant["clears"] = ["weekly"]
    _expire_windows(result, ctx.now)
    return result


def _read_claude_raw(account: Account, ctx: Context) -> dict:
    import oc_usage

    res = oc_usage.account_usage(account.label)
    if isinstance(res, tuple):
        raw = dict(res[0])
    else:
        raw = dict(res)
    return raw


def _context_get(ctx: Context) -> Callable[..., Any]:
    def get(path: str, timeout: int | None = None) -> Any:
        del timeout
        if path != "/api/integration":
            raise ValueError("subscription readers may read only the public integration list")
        return ctx.integrations()

    return get


def _read_chatgpt_raw(account: Account, ctx: Context) -> dict:
    import oc_usage

    return oc_usage.chatgpt_account_usage(account.label, get=_context_get(ctx))


def _read_new_raw(provider: str, account: Account, ctx: Context) -> dict:
    """Call A3 direct provider readers with zero force=, wake=, renew=, cache_dir=, or read-time writes."""
    import oc_usage  # noqa: F401 - ensures provider modules register with oc_usage_api
    import oc_usage_api

    credential_id = account.credentials[0].get("id")
    if provider == "openrouter":
        return oc_usage.oc_usage_openrouter.openrouter_usage(
            credential_id=credential_id,
            warn_below_usd=account.settings["warn_below_usd"],
            now=ctx.now,
        )
    if provider == "neon":
        import oc_usage_neon

        return oc_usage_neon.neon_usage(account=account.label, credential_id=credential_id, now=ctx.now)
    if provider == "ledger":
        return oc_usage.oc_usage_ledger.ledger_usage(account.label, account.settings, now=ctx.now)
    if provider in ("kimi", "zai", "grok", "ollama", "opendesign", "opencode-go", "commandcode"):
        return oc_usage_api.read_provider(
            provider,
            credential_id=credential_id,
            now=ctx.now,
        )
    raise RegistryError(f"unknown provider {provider!r}")


def _new_reader(provider: str) -> Callable[[Account, Context], dict]:
    return lambda account, ctx: _read_new_raw(provider, account, ctx)


def _claude_capabilities(account: Account | None, raw: dict | None) -> dict:
    return _static_capabilities("claude", account, raw)


def _chatgpt_capabilities(account: Account | None, raw: dict | None) -> dict:
    return _static_capabilities("chatgpt", account, raw)


def _new_capabilities(provider: str) -> Callable[[Account | None, dict | None], dict]:
    return lambda account, raw: _static_capabilities(provider, account, raw)


def _new_active(provider: str) -> Callable[[list[Account], Context], dict[str, bool | None]]:
    return lambda rows, ctx: _active_opencode(rows, ctx, provider)


def _new_normalize(account: Account, raw: dict, ctx: Context) -> dict:
    return conform(raw, account)


def _catalog_adapter(
    provider: str,
    title: str,
    legacy_key: str,
    active,
    read_raw,
    normalize,
    capabilities,
) -> Adapter:
    spec = _ap.provider_spec(provider)
    credential_kind = spec["credential_kind"]
    integration = spec["call_provider"] if credential_kind in ("opencode", "vela") else None
    settings = copy.deepcopy(PROVIDER_ALLOWED_SETTINGS.get(provider, {}))
    return Adapter(provider, title, credential_kind, integration, settings, legacy_key, active, read_raw, normalize, capabilities)


# @beacon[
#   id=oc-subscriptions@ADAPTERS,
#   slice_labels=opc-basic,opc-neon-usage,opc-provider-billing,
#   kind=ast,
#   comment=Built-in read-only account adapters in display order using declared schema settings (zero compat discovery, zero read-time renewals, Claude on Room.login_selection, Neon on native login file + Room.neon_gate).,
# ]
ADAPTERS: dict[str, Adapter] = {a.provider: a for a in (
    _catalog_adapter("claude", "Claude Max", "claude", _active_claude, _read_claude_raw, normalize_claude, _claude_capabilities),
    _catalog_adapter("chatgpt", "ChatGPT plan", "chatgpt", _active_chatgpt, _read_chatgpt_raw, normalize_chatgpt, _chatgpt_capabilities),
    _catalog_adapter("kimi", "Kimi Code", "kimi", _new_active("kimi"), _new_reader("kimi"), _new_normalize, _new_capabilities("kimi")),
    _catalog_adapter("zai", "Z.AI GLM Coding Plan", "zai", _new_active("zai"), _new_reader("zai"), _new_normalize, _new_capabilities("zai")),
    _catalog_adapter("grok", "Grok", "grok", _new_active("grok"), _new_reader("grok"), _new_normalize, _new_capabilities("grok")),
    _catalog_adapter("openrouter", "OpenRouter", "openrouter", _new_active("openrouter"), _new_reader("openrouter"), _new_normalize, _new_capabilities("openrouter")),
    _catalog_adapter("ollama", "Ollama Cloud", "ollama", _new_active("ollama"), _new_reader("ollama"), _new_normalize, _new_capabilities("ollama")),
    _catalog_adapter("opendesign", "Open Design", "opendesign", lambda rows, ctx: {a.id: None for a in rows}, _new_reader("opendesign"), _new_normalize, _new_capabilities("opendesign")),
    _catalog_adapter("opencode-go", "OpenCode Go", "opencode-go", _new_active("opencode-go"), _new_reader("opencode-go"), _new_normalize, _new_capabilities("opencode-go")),
    _catalog_adapter("commandcode", "Command Code", "commandcode", _new_active("commandcode"), _new_reader("commandcode"), _new_normalize, _new_capabilities("commandcode")),
    _catalog_adapter("neon", "Neon", "neon", _active_neon, _new_reader("neon"), _new_normalize, _new_capabilities("neon")),
    _catalog_adapter("ledger", "Usage-ledger summary", "ledger", lambda rows, ctx: {a.id: None for a in rows}, _new_reader("ledger"), _new_normalize, _new_capabilities("ledger")),
)}

assert set(ADAPTERS) == set(_ap.subscription_providers()), (
    f"ADAPTERS drift: {set(ADAPTERS) ^ set(_ap.subscription_providers())}"
)


_NO_RAW = object()


def _read_usage_account(
    item: Account,
    ctx: Context,
    raw: Any = _NO_RAW,
    raw_readings: dict[str, dict] | None = None,
) -> dict:
    """Read and normalize one account directly at the act with zero swallows, zero pace attachment, and zero writes."""
    adapter = ADAPTERS[item.provider]
    active = adapter.active([item], ctx).get(item.id)
    if not item.enabled:
        raw = {"status": "disabled", "windows": [], "balances": [], "notes": []}
    elif raw is _NO_RAW:
        raw = adapter.read_raw(item, ctx)
    if raw_readings is not None:
        raw_readings[item.id] = raw
    reading = adapter.normalize(item, raw, ctx)
    reading["account"]["active"] = active
    reading["capabilities"] = adapter.capabilities(item, raw)
    return reading


def _read_selected(
    registry: Registry,
    provider: str | None = None,
    *,
    providers: Any = None,
    ctx: Context | None = None,
    raw_readings: dict[str, dict] | None = None,
) -> list[dict]:
    if provider is not None and provider not in ADAPTERS:
        raise RegistryError(f"unknown provider {provider!r}; built-in: {', '.join(PROVIDERS)}")
    wanted = set(providers) if providers is not None else None
    selected = [
        a for a in registry.accounts
        if (provider is None or a.provider == provider) and (wanted is None or a.provider in wanted)
    ]
    ctx = ctx or Context()
    groups = [[a for a in selected if a.provider == name] for name in PROVIDERS]
    groups = [group for group in groups if group]

    def read_group(group: list[Account]) -> list[dict]:
        return [
            _read_usage_account(
                item,
                ctx,
                raw_readings.get(item.id, _NO_RAW) if raw_readings is not None else _NO_RAW,
                raw_readings,
            )
            for item in group
        ]

    if len(groups) < 2:
        return read_group(groups[0]) if groups else []
    with ThreadPoolExecutor(max_workers=len(groups)) as pool:
        readings = list(pool.map(read_group, groups))
    return [reading for group in readings for reading in group]


# @beacon[
#   id=oc-subscriptions@read_usage,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Read one declared subscription account directly at the act with zero renewals, zero pace attachment, zero native_quota refresh, and zero writes.,
# ]
def read_usage(ref: str, *, path: str | Path | None = None, ctx: Context | None = None) -> dict:
    """Read one normalized account directly at the act (read-only, zero renewals)."""
    ctx = ctx or Context()
    item = _resolve_account(_current_registry(path), ref)
    return _read_usage_account(item, ctx)


# @beacon[
#   id=oc-subscriptions@read_all,
#   slice_labels=opc-basic,opc-neon-usage,opc-provider-billing,
#   kind=ast,
#   comment=Read declared normalized accounts directly at the act with zero compat discovery, zero renewals, zero pace attachment, and zero writes.,
# ]
def read_all(provider: str | None = None, *, path: str | Path | None = None, ctx: Context | None = None) -> list[dict]:
    """Read all declared accounts (or one provider's) directly at the act."""
    return _read_selected(_current_registry(path), provider, ctx=ctx)


def _snapshot_from_readings(
    registry: Registry,
    readings: list[dict],
    generated_at: float,
    provider: str | None = None,
    *,
    engines: dict[str, Any] | None = None,
) -> dict:
    providers = []
    for name in PROVIDERS:
        if provider is not None and name != provider:
            continue
        group = [reading for reading in readings if reading.get("provider") == name]
        active = next(
            (
                reading["id"]
                for reading in group
                if isinstance(reading.get("account"), dict) and reading["account"].get("active") is True
            ),
            None,
        )
        providers.append({
            "provider": name,
            "title": ADAPTERS[name].title,
            "quota_kind": _static_capabilities(name, None)["quota_kind"],
            "active": active,
            "accounts": [reading["id"] for reading in group],
        })
    out: dict[str, Any] = {
        "schemaVersion": 1,
        "generated_at": generated_at,
        "registry": _registry_json(registry),
        "providers": providers,
        "accounts": readings,
    }
    if engines is not None:
        out["engines"] = engines
    return out


# @beacon[
#   id=oc-subscriptions@snapshot,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Build the normalized account snapshot at the act; include each engine's live diagnostic answer by default, while usage-only callers omit that unconsumed fan-out. Required account active facts remain live, with zero renewals, pace attachment or writes.,
# ]
def snapshot(
    provider: str | None = None, *, path: str | Path | None = None,
    ctx: Context | None = None, include_engines: bool = True,
) -> dict:
    """Read selected accounts and only the engine diagnostics the caller consumes."""
    if provider is not None and provider not in ADAPTERS:
        raise RegistryError(f"unknown provider {provider!r}; built-in: {', '.join(PROVIDERS)}")
    registry = _current_registry(path)
    ctx = ctx or Context()
    readings = _read_selected(registry, provider, ctx=ctx)
    engines = _engine_answers(ctx) if include_engines else None
    return _snapshot_from_readings(registry, readings, time.time(), provider, engines=engines)


# @beacon[
#   id=oc-subscriptions@readings,
#   slice_labels=opc-provider-billing,opc-pane,
#   kind=ast,
#   comment=The one usage reply reads selected live accounts and their required active flags without building discarded engine diagnostics. Attach saved readings once for not-ok accounts and report saved errors without dropping live accounts; registry errors and provider semantics stay unchanged.,
# ]
def readings(*, provider=None, account=None, db=None) -> dict:
    """Compose live quota and saved readings once, without unused engine diagnostics or a second matcher."""
    from usage_db_quota import SavedReadingsError, default_db, saved_readings

    if account is not None:
        if ":" not in account or not all(account.split(":", 1)):
            raise RegistryError("account must be P:LABEL")
        item = read_usage(account)
        result = _snapshot_from_readings(_current_registry(None), [item], time.time(), item["provider"])
    else:
        result = snapshot(provider, include_engines=False)
    result.pop("engines", None)
    result.update(backend="usage", saved_error=None)
    ids = [item["id"] for item in result["accounts"] if item["status"] != "ok"]
    if ids:
        try:
            saved = saved_readings(default_db() if db is None else db, ids)
        except SavedReadingsError as error:
            result["saved_error"] = str(error)
        else:
            for item in result["accounts"]:
                if item["status"] != "ok" and item["id"] in saved:
                    item["saved"] = saved[item["id"]]
    return result


def _switch_result(
    item: Account,
    mode: str | None,
    phase: str,
    attempted: bool,
    from_id: str | None,
    detail: str,
    *,
    command: str | None = None,
    proof: dict | None = None,
    native: dict | None = None,
) -> dict:
    return {
        "schemaVersion": 1,
        "ok": phase in {"confirmed", "switched", "unchanged"},
        "id": item.id,
        "provider": item.provider,
        "label": item.label,
        "mode": mode,
        "phase": phase,
        "attempted": attempted,
        "from_id": from_id,
        "detail": _clean_text(detail) or "",
        "proof": proof,
        "command": command,
        "native": native or {},
    }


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
    return {
        "label": row.get("label"),
        "identity": row.get("identity"),
        "scope": row.get("scope"),
        "version": row.get("version"),
    }


def _claude_native(native: dict) -> dict:
    return {
        "action": native.get("action"),
        "outcome": native.get("outcome"),
        "changed": native.get("changed"),
        "version": native.get("version"),
        "account": _claude_selector(native.get("account") or native.get("selection")),
    }


# @beacon[
#   id=oc-subscriptions@_switch_claude,
#   slice_labels=opc-provider-billing,opc-claude-seats,
#   kind=ast,
#   comment=Claude switch adapter reading current selection strictly via Room.login_selection() (never claude-account.json) and delegating new_work to built oc_claude_accounts.use(label, expected_version=...) while migrate returns Manager-only command.,
# ]
def _switch_claude(
    item: Account,
    mode: str,
    expected_active: str | None,
    registry: Registry,
    ctx: Context,
) -> dict:
    sel = ctx.claude_selection()
    before = sel.get("data") if sel.get("status") == "ok" else None
    before_label = before.get("label") if isinstance(before, dict) else None
    before_version = before.get("version") if isinstance(before, dict) else None
    from_id = f"claude:{before_label}" if before_label else None

    if mode == "migrate":
        command = f"oc.sh claude_restart --account {item.label} --close-idle"
        return _switch_result(
            item,
            mode,
            "manager_action",
            False,
            from_id,
            "the Manager must run this guarded Claude migration as the last act of its turn; "
            "the registry did not restart or switch anything",
            command=command,
        )

    expected = _expected_account(registry, item, expected_active)
    if expected is not None:
        if sel.get("status") == "not_known":
            return _switch_result(
                item,
                mode,
                "not_known",
                False,
                None,
                f"current Claude selection could not be read from Room.login_selection ({sel.get('error')}); nothing was selected",
            )
        if before_label != expected.label and before_label != item.label:
            return _switch_result(
                item,
                mode,
                "conflict",
                False,
                from_id,
                f"Claude selection moved; expected {expected.label}, found {before_label or 'not_recorded'}; nothing was selected",
            )

    import oc_claude_accounts
    from oc_backend import SeatError

    try:
        native = oc_claude_accounts.use(item.label, expected_version=before_version)
    except (ValueError, OSError, RuntimeError, SeatError) as exc:
        msg = str(exc)
        phase = "conflict" if "selection moved" in msg.lower() else "failed"
        return _switch_result(item, mode, phase, True, from_id, msg)

    row = native.get("account") or native.get("selection")
    selector = _claude_selector(row)
    public_native = _claude_native(native)
    outcome = native.get("outcome")
    if outcome == "the selection moved":
        return _switch_result(item, mode, "conflict", True, from_id, str(native.get("detail") or outcome), proof=selector, native=public_native)
    if selector is not None and selector["label"] != item.label:
        return _switch_result(
            item,
            mode,
            "failed",
            True,
            from_id,
            f"Claude selection answer did not confirm {item.label}; found {selector['label']}",
            proof=selector,
            native=public_native,
        )
    changed = outcome == "committed" or native.get("changed") is True
    phase = "confirmed" if changed else "unchanged"
    detail = (
        f"{item.label} is now Claude's selected login for new work"
        if changed
        else f"{item.label} is already Claude's selected login for new work"
    )
    detail += "; running sessions keep their login; no restart."
    return _switch_result(item, mode, phase, changed, from_id, detail, proof=selector, native=public_native)


def _chatgpt_account_id(ctx: Context, credential_id: Any) -> str | None:
    if not isinstance(credential_id, str):
        return None
    try:
        registry = ctx.chatgpt_registry()
    except Exception:  # noqa: BLE001
        return None
    for label, binding in registry.items():
        if getattr(binding, "credential_id", None) == credential_id:
            return f"chatgpt:{label}"
    return None


# @beacon[
#   id=oc-subscriptions@_switch_chatgpt,
#   slice_labels=opc-provider-billing,
#   kind=ast,
#   comment=ChatGPT switch adapter delegating strictly to rebuilt R18 oc_chatgpt_accounts.use_account (zero verification turn, propagating switched/unchanged/conflict/not_known/failed verbatim).,
# ]
def _switch_chatgpt(
    item: Account,
    mode: str,
    expected_active: str | None,
    registry: Registry,
    ctx: Context,
) -> dict:
    expected = _expected_account(registry, item, expected_active)
    import chatgpt_accounts
    import oc_chatgpt_accounts

    try:
        target = chatgpt_accounts.account_for_label(item.label, path=ctx.chatgpt_path)
        expected_credential = None
        if expected is not None:
            expected_binding = chatgpt_accounts.account_for_label(expected.label, path=ctx.chatgpt_path)
            expected_credential = expected_binding.credential_id
            if not expected_credential:
                raise RegistryError(f"expected active account {expected.id} has no mapped OpenCode credential")
        native = oc_chatgpt_accounts.use_account(target, expected_active_id=expected_credential)
    except chatgpt_accounts.RegistryError as exc:
        return _switch_result(item, mode, "failed", False, None, str(exc))

    from_id = _chatgpt_account_id(ctx, native.get("fromCredentialId"))
    attempted = native.get("attempted") is True
    raw_phase = native.get("phase")
    if raw_phase in {"switched", "unchanged", "conflict", "not_known", "failed"}:
        phase = raw_phase
    elif native.get("ok"):
        phase = "switched" if attempted else "unchanged"
    else:
        phase = "failed"
    detail = native.get("detail") or "ChatGPT switch failed"
    public_native = {
        k: native.get(k)
        for k in ("ok", "phase", "attempted", "restored", "fromCredentialId", "label", "nativeProblem", "verification", "limits", "active_before", "active_after", "activation")
        if k in native
    }
    return _switch_result(item, mode, phase, attempted, from_id, detail, proof=native.get("active_after"), native=public_native)


SWITCHES: dict[str, Callable] = {"claude": _switch_claude, "chatgpt": _switch_chatgpt}


# @beacon[
#   id=oc-subscriptions@switch_account,
#   slice_labels=opc-basic,opc-claude-seats,opc-provider-billing,
#   kind=ast,
#   comment=Route explicit account switches across providers: Claude via Room.login_selection + oc_claude_accounts.use, ChatGPT via R18 oc_chatgpt_accounts.use_account, and Neon manual `agy acp --login` instructions only (zero declaration writes).,
# ]
def switch_account(
    ref: str,
    mode: str | None = None,
    *,
    expected_active: str | None = None,
    path: str | Path | None = None,
    ctx: Context | None = None,
) -> dict:
    """Dispatch explicit account switch to built owners; Neon returns manual sign-in instructions only."""
    registry = _current_registry(path)
    item = _resolve_account(registry, ref)
    ctx = ctx or Context()
    if item.provider == "neon":
        if mode not in (None, "manual"):
            raise RegistryError("Neon supports manual sign-in instructions only (`agy acp --login`)")
        gate = ctx.neon_gate()
        return _switch_result(
            item,
            "manual",
            "manager_action",
            False,
            None,
            "Run the official native sign-in command and choose the intended account. "
            "The registry did not change authentication; running work is not interrupted.",
            command="agy acp --login",
            proof={"identity": item.credentials[0].get("id"), "label": item.label, "neon_gate": gate},
        )
    modes = SWITCH_MODES.get(item.provider, ())
    selected_mode = (modes[0] if modes else None) if mode is None else mode
    wrapper = SWITCHES.get(item.provider)
    if wrapper is None:
        return _switch_result(
            item, selected_mode, "unsupported", False, None,
            UNSUPPORTED_SWITCH_REASONS[item.provider],
        )
    if selected_mode not in modes:
        raise RegistryError(f"{item.provider} switch mode must be one of {', '.join(modes)}")
    return wrapper(item, selected_mode, expected_active, registry, ctx)


# @beacon[
#   id=oc-subscriptions@use_command,
#   slice_labels=opc-basic,opc-claude-seats,opc-provider-billing,
#   kind=ast,
#   comment=Emit normalized subscription switch result as JSON or detail plus Manager command; confirmed, switched, and unchanged exit zero, all other phases exit one.,
# ]
def _use_command(args: argparse.Namespace) -> int:
    try:
        result = switch_account(args.ref, mode=args.mode, expected_active=getattr(args, "expected_active", None))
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
    return 0 if result["phase"] in {"confirmed", "switched", "unchanged"} else 1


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
    return out


def _compact_account(reading: dict) -> dict:
    acct = reading.get("account") if isinstance(reading.get("account"), dict) else {}
    out: dict[str, Any] = {"id": reading.get("id"), "provider": reading.get("provider"), "status": reading.get("status")}
    if acct.get("active") is True:
        out["active"] = True
    age = _epoch_int(reading.get("age_seconds"))
    if age is not None:
        out["age_seconds"] = age
    if reading.get("error"):
        out["error"] = reading["error"]
    windows = [_compact_window(w) for w in (reading.get("windows") or []) if isinstance(w, dict)]
    if windows:
        out["windows"] = windows
    balances = [
        cb for b in (reading.get("balances") or [])
        if isinstance(b, dict) and (cb := _compact_balance(b)) is not None
    ]
    if balances:
        out["balances"] = balances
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
    if pd.get("eligible") is False:
        out["eligible"] = False
    if pd.get("model_covered") is False:
        out["model_covered"] = False
    unpriced = pd.get("unpriced_calls")
    if isinstance(unpriced, int) and not isinstance(unpriced, bool) and unpriced > 0:
        out["unpriced_calls"] = unpriced
    return out


def _compact_snapshot(result: dict, *, include_all: bool = False) -> dict:
    accounts_out: list[dict] = []
    omitted_disabled = 0
    for reading in result.get("accounts") or []:
        if not include_all and reading.get("status") == "disabled":
            omitted_disabled += 1
            continue
        accounts_out.append(_compact_account(reading))
    raw_providers = result.get("providers") or []
    present = {acct["provider"] for acct in accounts_out}
    providers_out: list[dict[str, Any]] = []
    for row in raw_providers:
        name = row.get("provider")
        if name not in present and len(raw_providers) > 1:
            continue
        entry: dict[str, Any] = {"provider": name}
        if row.get("active"):
            entry["active"] = row["active"]
        providers_out.append(entry)
    out: dict[str, Any] = {"schemaVersion": result.get("schemaVersion", 1)}
    generated_at = _epoch_int(result.get("generated_at"))
    if generated_at is not None:
        out["generated_at"] = generated_at
    reg = result.get("registry") if isinstance(result.get("registry"), dict) else {}
    if reg.get("source") == "no_registry" or reg.get("error") or reg.get("warnings"):
        out["registry"] = {k: v for k, v in reg.items() if v is not None and v != []}
    if result.get("engines") is not None:
        out["engines"] = result["engines"]
    out["providers"] = providers_out
    if omitted_disabled:
        out["omitted_disabled"] = omitted_disabled
    out["accounts"] = accounts_out
    return out


# @beacon[
#   id=oc-subscriptions@snapshot_command,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Print read-only concise subscription snapshot JSON with zero read-time renewals or pace projections; propagates malformed registry errors loudly and exits non-zero when no selected account reading is ok.,
# ]
def _snapshot_command(args: argparse.Namespace) -> int:
    try:
        result = snapshot(provider=args.provider)
    except RegistryError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    view = _compact_snapshot(result, include_all=bool(getattr(args, "all", False)))
    print(json.dumps(view, ensure_ascii=False, separators=(",", ":")))
    return 0 if any(reading.get("ok") is True for reading in result["accounts"]) else 1


def _registry_json(registry: Registry) -> dict:
    return {
        "source": registry.source,
        "path": registry.path,
        "error": registry.error,
        "warnings": list(registry.warnings),
    }


def _list_command(as_json: bool, *, path: str | Path | None = None, ctx: Context | None = None) -> int:
    ctx = ctx or Context()
    try:
        registry = _current_registry(path)
    except RegistryError as exc:
        if as_json:
            print(json.dumps({"ok": False, "registry": {"source": "invalid", "path": str(registry_path(path)), "error": str(exc)}}, ensure_ascii=False))
        else:
            print(f"❌ subscriptions.json: {exc}")
        return 1
    rows = _status_from_registry(registry, None, ctx)
    engines = _engine_answers(ctx)
    if as_json:
        print(json.dumps({"registry": _registry_json(registry), "accounts": rows, "engines": engines}, ensure_ascii=False))
        return 0
    if registry.source == "no_registry":
        print(f"no_registry: {registry.path} does not exist (showing live engine answers below)")
    for row in rows:
        active = "not_known" if row["active"] is None else "active" if row["active"] else "not active"
        kinds = ",".join(dict.fromkeys(c["kind"] for c in row["credentials"]))
        plan = f" · {row['plan']}" if row["plan"] else ""
        enabled = "enabled" if row["enabled"] else "disabled"
        print(f"{row['id']} · {row['title']}{plan} · {enabled} · {row['origin']} · {active} · {kinds}")
    print(f"engine claude: {engines['claude']['status']}")
    print(f"engine opencode: {engines['opencode']['status']}")
    print(f"engine chatgpt: {engines['chatgpt']['status']}")
    print(f"engine neon: login={engines['neon']['login'].get('status')} gate={engines['neon']['gate'].get('status')}")
    return 0


def _enrolment_problems(ctx: Context) -> tuple[list[str], list[str]]:
    problems: list[str] = []
    notes: list[str] = []
    claude_sel = ctx.claude_selection()
    if claude_sel["status"] == "not_known":
        problems.append(f"Claude Room.login_selection not_known: {claude_sel['error']}")
    elif claude_sel["status"] == "not_recorded":
        notes.append("Claude Room.login_selection: not_recorded")
    else:
        notes.append(f"Claude Room.login_selection: {claude_sel['data'].get('label')} (v{claude_sel['data'].get('version')})")

    try:
        cg = ctx.chatgpt_registry()
        notes.append(f"ChatGPT registry: {len(cg)} account(s)")
    except Exception as exc:  # noqa: BLE001 - report missing/invalid ChatGPT registry loudly
        problems.append(f"ChatGPT registry invalid or missing: {_clean_text(exc) or type(exc).__name__}")

    neon_gate = ctx.neon_gate()
    if neon_gate["status"] == "ok":
        notes.append(f"Neon gate: {neon_gate['data'].get('state')} (v{neon_gate['data'].get('version')})")
    else:
        notes.append(f"Neon gate: {neon_gate['status']}")
    return problems, notes


# @beacon[
#   id=oc-subscriptions@enroll,
#   slice_labels=opc-basic,opc-neon-usage,opc-provider-billing,
#   kind=ast,
#   comment=R16 sole registry writer: takes exclusive fcntl.flock on the registry directory inode (zero lock file, serializes across os.replace), validates existing + new entry against subscriptions.schema.json, fsyncs temp file, re-checks SHA-256 refusing registry_changed on concurrent hand edits, atomically os.replace()s, and fsyncs the directory.,
# ]
def enroll(
    entry: dict[str, Any],
    *,
    path: str | Path | None = None,
    _before_recheck_hook: Callable[[Path], None] | None = None,
) -> dict[str, Any]:
    """Atomically enroll or update one validated account entry under R16's directory-inode flock."""
    if not isinstance(entry, dict):
        raise RegistryError("enroll entry must be a JSON object")
    provider = entry.get("provider")
    label = entry.get("label")
    if provider not in PROVIDERS:
        raise RegistryError(f"unknown provider {provider!r}; built-in: {', '.join(PROVIDERS)}")
    if not isinstance(label, str) or not LABEL_RE.fullmatch(label):
        raise RegistryError("label must match ^[a-z0-9][a-z0-9-]{0,31}$")
    if provider == "neon" and label in ("host", "unattributed"):
        raise RegistryError("enroll rejects diagnostic Neon labels 'host' and 'unattributed'")

    where = registry_path(path)
    where.parent.mkdir(parents=True, exist_ok=True)
    dir_fd = os.open(str(where.parent), os.O_RDONLY | os.O_DIRECTORY)
    tmp_path: Path | None = None
    try:
        fcntl.flock(dir_fd, fcntl.LOCK_EX)
        try:
            before_bytes = where.read_bytes()
            before_sha: str | None = hashlib.sha256(before_bytes).hexdigest()
        except FileNotFoundError:
            before_bytes = None
            before_sha = None
        except OSError as exc:
            raise RegistryError(f"{where}: cannot read registry ({type(exc).__name__})") from None

        if before_bytes is not None:
            try:
                raw = json.loads(before_bytes.decode("utf-8"))
            except (UnicodeDecodeError, TypeError, ValueError):
                raise RegistryError(f"{where}: invalid JSON") from None
            _validate_raw(raw, where)
            updated = copy.deepcopy(raw)
        else:
            updated = {"schemaVersion": 1, "accounts": []}

        new_entry = copy.deepcopy(entry)
        replaced = False
        for idx, existing in enumerate(updated["accounts"]):
            if existing.get("provider") == provider and existing.get("label") == label:
                updated["accounts"][idx] = new_entry
                replaced = True
                break
        if not replaced:
            updated["accounts"].append(new_entry)

        # Validate the entire resulting registry document before writing a single byte.
        _validate_raw(updated, where)

        payload = (json.dumps(updated, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        fd, tmp_name = tempfile.mkstemp(prefix=".subscriptions.", suffix=".tmp", dir=str(where.parent))
        tmp_path = Path(tmp_name)
        try:
            os.chmod(tmp_path, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            if tmp_path.exists():
                tmp_path.unlink()
            raise

        if _before_recheck_hook is not None:
            _before_recheck_hook(where)

        try:
            current_sha: str | None = hashlib.sha256(where.read_bytes()).hexdigest()
        except FileNotFoundError:
            current_sha = None
        if current_sha != before_sha:
            tmp_path.unlink(missing_ok=True)
            tmp_path = None
            raise RegistryError(f"registry_changed: {where} changed during enroll; nothing written")

        os.replace(tmp_path, where)
        tmp_path = None
        os.fsync(dir_fd)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        try:
            fcntl.flock(dir_fd, fcntl.LOCK_UN)
        finally:
            os.close(dir_fd)

    return {
        "ok": True,
        "id": f"{provider}:{label}",
        "path": str(where),
        "created": before_sha is None,
        "updated": replaced,
        "native_authentication_changed": False,
    }


def _build_enroll_entry(args: argparse.Namespace) -> dict[str, Any]:
    if ":" not in args.ref:
        raise RegistryError("enroll takes <provider>:<label> (e.g. neon:home)")
    provider, label = args.ref.split(":", 1)
    if provider not in ADAPTERS:
        raise RegistryError(f"unknown provider {provider!r}; built-in: {', '.join(PROVIDERS)}")
    adapter = ADAPTERS[provider]
    entry: dict[str, Any] = {"provider": provider, "label": label}
    if getattr(args, "plan", None):
        entry["plan"] = args.plan
    kind = adapter.credential_kind
    if kind == "local":
        identity = args.identity.strip().lower() if getattr(args, "identity", None) else None
        entry["credentials"] = [{"kind": "local", "id": identity}]
    elif kind in ("enrolled", "vela", "ledger"):
        entry["credentials"] = [{"kind": kind}]
    else:
        integration = getattr(args, "integration", None) or adapter.integration
        cred_id = getattr(args, "credential_id", None)
        entry["credentials"] = [{"kind": "opencode", "integration": integration, "id": cred_id}]
    settings: dict[str, Any] = {}
    if provider == "ledger":
        raw_providers = getattr(args, "providers", None) or []
        settings["providers"] = list(raw_providers)
    elif provider == "kimi" and getattr(args, "region", None):
        settings["region"] = args.region
    elif provider == "openrouter" and getattr(args, "warn_below_usd", None) is not None:
        settings["warn_below_usd"] = args.warn_below_usd
    if settings:
        entry["settings"] = settings
    return entry


def _check_command(as_json: bool, *, path: str | Path | None = None, ctx: Context | None = None) -> int:
    where = registry_path(path)
    ctx = ctx or Context()
    problems: list[str] = []
    notes: list[str] = []
    registry: Registry | None = None
    try:
        registry = load(where)
        notes.extend(registry.warnings)
    except RegistryError as exc:
        problems.append(str(exc))
    enrolment_problems, enrolment_notes = _enrolment_problems(ctx)
    problems.extend(enrolment_problems)
    notes.extend(enrolment_notes)
    try:
        mode = stat.S_IMODE(where.stat().st_mode)
        if mode & 0o077:
            notes.append(f"{where}: mode {mode:04o} is wider than 0600 (not enforced)")
        else:
            notes.append(f"{where}: mode {mode:04o}")
    except FileNotFoundError:
        notes.append(f"{where}: no_registry (file absent; run `oc.sh subscriptions enroll` to create)")
    except OSError as exc:
        problems.append(f"{where}: cannot inspect mode ({type(exc).__name__})")
    valid = not problems
    if as_json:
        reg_payload = (
            _registry_json(registry)
            if registry is not None
            else {"source": "invalid", "path": str(where), "error": problems[0] if problems else None, "warnings": []}
        )
        print(json.dumps({"valid": valid, "registry": reg_payload, "problems": problems, "notes": notes}, ensure_ascii=False))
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
#   comment=CLI entry point for oc.sh subscriptions list|check|snapshot|use|enroll: read-only display verbs with zero read-time renewals or compat discovery, R16 directory-locked enroll, and explicit built-owner switch dispatch.,
# ]
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="oc.sh subscriptions", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("list", "check"):
        command = sub.add_parser(name)
        command.add_argument("--json", action="store_true")
    snap = sub.add_parser(
        "snapshot",
        help="print concise read-only subscription quota JSON",
        description="Print concise read-only subscription quota JSON directly at the act (disabled accounts omitted unless --all).",
    )
    snap.add_argument("--provider", choices=PROVIDERS, help="read only this provider")
    snap.add_argument("--all", action="store_true", help="include disabled accounts")
    use = sub.add_parser("use")
    use.add_argument("ref")
    use.add_argument("--mode")
    use.add_argument("--expected-active", default=None)
    use.add_argument("--json", action="store_true")
    enroll_p = sub.add_parser("enroll", help="atomically enroll or update one account under R16 directory-inode flock")
    enroll_p.add_argument("ref", help="<provider>:<label>, e.g. neon:home")
    enroll_p.add_argument("--identity", help="public native account identity for local providers (e.g. neon)")
    enroll_p.add_argument("--integration", help="OpenCode integration id for opencode providers")
    enroll_p.add_argument("--credential-id", help="saved OpenCode credential id")
    enroll_p.add_argument("--plan", help="optional display plan name")
    enroll_p.add_argument("--providers", nargs="+", help="provider ids for a ledger account")
    enroll_p.add_argument("--region", choices=("global", "cn"), help="region for a kimi account")
    enroll_p.add_argument("--warn-below-usd", type=float, default=None, help="threshold for openrouter")
    enroll_p.add_argument("--json", action="store_true")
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
            result = enroll(_build_enroll_entry(args))
        except RegistryError as error:
            if args.json:
                print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False))
                return 1
            print(str(error), file=sys.stderr)
            return 1
        print(json.dumps(result) if args.json else f"Enrolled {result['id']}; native authentication is unchanged")
        return 0
    return 2


if __name__ == "__main__":
    def interrupted(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    raise SystemExit(main())
