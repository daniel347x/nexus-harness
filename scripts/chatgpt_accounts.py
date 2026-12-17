#!/usr/bin/env python3
"""chatgpt_accounts.py — fixed-path ChatGPT account registry and R11 login evidence.

Each label in ``~/.config/opencode-companion/chatgpt-accounts.json`` maps one native Codex login
folder (``codex_home``) to its saved OpenCode credential ID (``opencode_credential_id``) and optional
non-secret ChatGPT OAuth account ID (``chatgpt_account_id``):

    {
      "personal": {"codex_home": "/home/dan/.codex",      "opencode_credential_id": "cred_…", "chatgpt_account_id": "acct_…"},
      "work":     {"codex_home": "/home/dan/.codex-work", "opencode_credential_id": "cred_…", "chatgpt_account_id": "acct_…"}
    }

Three facts are kept strictly separate:
1. Live OpenCode active selection from public ``GET /api/integration`` at the act (never ``/api/credential``).
2. Codex credential auth/quota (bound only to ``<codex_home>/auth.json``; never proves OpenCode inference usability).
3. R11 ``proxy_exchanges`` rows read directly via ``Room.proxy_exchanges_by_account`` (what was sent and what the
   upstream answered; never billed attribution, inference completion, or present login readiness).
"""
from __future__ import annotations

import inspect
import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

INTEGRATION_ROUTE = "/api/integration"  # public, secret-free: Integration.Info[] with connections
OPENAI_INTEGRATION_ID = "openai"
FIELDS = ("codex_home", "opencode_credential_id", "chatgpt_account_id")
CODEX_QUOTA_NOTE = (
    "Codex credential auth/quota (`oc.sh usage --provider chatgpt`) is bound to that Codex home's "
    "own credential only and never proves OpenCode loaded the paired OpenCode credential or can "
    "run inference on it."
)
EVIDENCE_NOTE = (
    "R11 proxy_exchanges rows record what the proxy sent and what the upstream answered; "
    "never which account was billed, that inference completed, or that a saved login is ready now."
)

Get = Callable[..., Any]


class RegistryError(RuntimeError):
    """The registry is absent or malformed; never guessed around."""

    def __init__(self, message: str, *, code: str = "invalid_registry", public_detail: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.public_detail = public_detail or code


@dataclass(frozen=True)
class Account:
    label: str
    codex_home: Path
    credential_id: str | None = None
    chatgpt_account_id: str | None = None

    @property
    def auth_path(self) -> Path:
        return self.codex_home / "auth.json"


def registry_path() -> Path:
    return Path.home() / ".config/opencode-companion/chatgpt-accounts.json"


def _where(path: str | Path | None) -> Path:
    return Path(path) if path is not None else registry_path()


def _home(value: Any, label: str, path: Path) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise RegistryError(
            f"the ChatGPT account {label} in {path} has no usable codex_home",
            code="invalid_codex_home",
            public_detail="ChatGPT account entry has no usable codex_home",
        )
    expanded = Path(value.strip()).expanduser()
    if not expanded.is_absolute():
        raise RegistryError(
            f"the ChatGPT account {label} in {path} has a relative codex_home {value!r}; "
            "use an absolute path",
            code="relative_codex_home",
            public_detail="ChatGPT account entry has a relative codex_home; use an absolute path",
        )
    home = Path(os.path.abspath(expanded))
    if home.exists() and not home.is_dir():
        raise RegistryError(
            f"the ChatGPT account {label} in {path} has codex_home {home}, which is not a directory",
            code="codex_home_not_directory",
            public_detail="ChatGPT account entry codex_home is not a directory",
        )
    return home


# @beacon[
#   id=chatgpt-accounts@load_registry,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Reads the fixed-path ~/.config/opencode-companion/chatgpt-accounts.json (or explicit test path) label -> {codex_home, opencode_credential_id, chatgpt_account_id?} registry; validates unique non-empty strings without inferring chatgpt_account_id from auth.json or secrets, and raises RegistryError loudly on missing/malformed files.,
# ]
def load_registry(path: str | Path | None = None) -> dict[str, Account]:
    """Read configured ChatGPT accounts from the fixed registry path (or explicit test path).

    Raises RegistryError when the file is missing, unreadable, or malformed; never returns a legacy default.
    """
    where = _where(path)
    try:
        text = where.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise RegistryError(
            f"no ChatGPT account registry at {where}; create it with one entry per native Codex "
            "login (label → codex_home and opencode_credential_id)",
            code="missing_registry",
            public_detail="no ChatGPT account registry configured",
        ) from None
    except UnicodeDecodeError:
        raise RegistryError(
            f"the ChatGPT account registry {where} is not valid UTF-8",
            code="invalid_utf8",
            public_detail="ChatGPT account registry is not valid UTF-8",
        ) from None
    except OSError as exc:
        raise RegistryError(
            f"cannot read the ChatGPT account registry {where} ({type(exc).__name__})",
            code="registry_unreadable",
            public_detail=f"ChatGPT account registry unreadable ({type(exc).__name__})",
        ) from None
    try:
        raw = json.loads(text)
    except (TypeError, ValueError):
        raise RegistryError(
            f"the ChatGPT account registry {where} is not valid JSON",
            code="invalid_json",
            public_detail="ChatGPT account registry is not valid JSON",
        ) from None
    if not isinstance(raw, dict):
        raise RegistryError(
            f"the ChatGPT account registry {where} must be a JSON object mapping account label to "
            "its {codex_home, opencode_credential_id} record",
            code="invalid_registry_shape",
            public_detail="ChatGPT account registry must be a JSON object",
        )
    accounts: dict[str, Account] = {}
    homes: dict[str, str] = {}
    credentials: dict[str, str] = {}
    chatgpt_ids: dict[str, str] = {}
    for label, entry in raw.items():
        if not isinstance(label, str) or not label.strip():
            raise RegistryError(f"empty ChatGPT account label in {where}")
        if not isinstance(entry, dict):
            raise RegistryError(f"the ChatGPT account {label} in {where} must be a JSON object")
        extra = sorted(set(entry) - set(FIELDS))
        if extra:
            raise RegistryError(
                f"the ChatGPT account {label} in {where} has unknown field(s) "
                f"{', '.join(extra)}; allowed: {', '.join(FIELDS)}"
            )
        if "codex_home" not in entry:
            raise RegistryError(f"the ChatGPT account {label} in {where} has no codex_home")
        home = _home(entry["codex_home"], label, where)
        real = os.path.realpath(home)
        if real in homes:
            raise RegistryError(
                f"ChatGPT accounts {homes[real]} and {label} share codex_home {home}; each account "
                "needs its own login folder"
            )
        homes[real] = label
        credential = entry.get("opencode_credential_id")
        if credential is not None:
            if not isinstance(credential, str) or not credential.strip():
                raise RegistryError(f"the ChatGPT account {label} in {where} has an empty opencode_credential_id")
            credential = credential.strip()
            if credential in credentials:
                raise RegistryError(
                    f"ChatGPT accounts {credentials[credential]} and {label} share OpenCode "
                    f"credential {credential}; one saved credential is one account"
                )
            credentials[credential] = label
        chatgpt_id = entry.get("chatgpt_account_id")
        if chatgpt_id is not None:
            if not isinstance(chatgpt_id, str) or not chatgpt_id.strip():
                raise RegistryError(f"the ChatGPT account {label} in {where} has an empty chatgpt_account_id")
            chatgpt_id = chatgpt_id.strip()
            if chatgpt_id in chatgpt_ids:
                raise RegistryError(
                    f"ChatGPT accounts {chatgpt_ids[chatgpt_id]} and {label} share chatgpt_account_id "
                    f"{chatgpt_id}; one ChatGPT account id is one account"
                )
            chatgpt_ids[chatgpt_id] = label
        accounts[label] = Account(
            label=label,
            codex_home=home,
            credential_id=credential,
            chatgpt_account_id=chatgpt_id,
        )
    return accounts


def lookup_account(registry: dict[str, Account] | None, label: str, path: str | Path | None = None) -> Account:
    """The configured account for `label`; an absent registry or unknown label is a clear RegistryError."""
    where = _where(path)
    if registry is None:
        raise RegistryError(
            f"no ChatGPT account registry at {where}; create it with one entry per native Codex "
            "login (label → codex_home and opencode_credential_id)",
            code="missing_registry",
        )
    account = registry.get(label)
    if account is None:
        known = ", ".join(registry) or "none"
        raise RegistryError(f"{label} is not a configured ChatGPT account in {where}; configured: {known}")
    return account


def account_for_label(label: str, path: str | Path | None = None) -> Account:
    return lookup_account(load_registry(path), label, path)


def _unknown(detail: str) -> dict[str, Any]:
    return {
        "known": False,
        "status": "not_known",
        "credential_id": None,
        "credential_label": None,
        "detail": detail,
    }


def _error_name(error: BaseException) -> str:
    status = getattr(error, "status", None)
    if isinstance(status, int) and not isinstance(status, bool):
        return f"HTTP {status}"
    code = getattr(error, "code", None)
    if isinstance(code, int) and not isinstance(code, bool):
        return f"HTTP {code}"
    return type(error).__name__


def _public_integrations(path: str, timeout: int | None = None) -> Any:
    import oc_client  # lazy: listing/rendering needs no OpenCode client

    if timeout is None:
        return oc_client.oc_get(path)
    return oc_client.oc_get(path, timeout=timeout)


def _call_get(get: Get | None, route: str) -> Any:
    reader = get or _public_integrations
    if get is None:
        return reader(route)
    try:
        sig = inspect.signature(reader)
        params = list(sig.parameters.values())
        accepts_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
        accepts_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
        has_timeout = "timeout" in sig.parameters
        required_pos = [
            p for p in params
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            and p.default is inspect.Parameter.empty
        ]
        if has_timeout:
            return reader(route, timeout=None)
        if len(required_pos) >= 2:
            return reader(route, None)
        if accepts_varargs or accepts_varkw:
            return reader(route)
    except (TypeError, ValueError):
        pass
    return reader(route)


# @beacon[
#   id=chatgpt-accounts@opencode_active,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Projects the active saved OpenAI connection from the shared public GET /api/integration inventory; index zero is authoritative and unreadable or environment-key active returns status='not_known' naming the failure. Never calls /api/credential.,
# ]
def opencode_active(get: Get | None = None) -> dict[str, Any]:
    """{known, status, credential_id, credential_label, detail} for OpenCode's active OpenAI account."""
    return native_inventory(get)["active"]


# @beacon[
#   id=chatgpt-accounts@native_inventory,
#   slice_labels=opc-basic,opc-pane,opc-provider-billing,
#   kind=ast,
#   comment=Lists public saved OpenAI credential IDs, labels, and methods from GET /api/integration; preserves index-zero active semantics, strips secret fields, and returns explicit status='not_known' naming error types on failure without swallows.,
# ]
def native_inventory(get: Get | None = None) -> dict[str, Any]:
    """Secret-free native selection truth from GET /api/integration, returning explicit not_known on failure."""
    def failed(detail: str) -> dict[str, Any]:
        return {
            "available": False,
            "status": "not_known",
            "accounts": [],
            "active": _unknown(detail),
            "error": detail,
        }

    try:
        integrations = _call_get(get, INTEGRATION_ROUTE)
    except Exception as exc:  # noqa: BLE001 - report explicit not_known naming error type without leaking secrets
        return failed(f"not_known: OpenCode /api/integration read failed ({_error_name(exc)})")
    if not isinstance(integrations, list):
        return failed("not_known: OpenCode returned an unexpected integration list")
    integration = next(
        (item for item in integrations if isinstance(item, dict) and item.get("id") == OPENAI_INTEGRATION_ID),
        None,
    )
    if integration is None:
        return failed("not_known: OpenCode lists no openai integration")
    connections = integration.get("connections")
    if not isinstance(connections, list) or not connections:
        return {
            "available": True,
            "status": "not_known",
            "accounts": [],
            "active": _unknown("not_known: OpenCode lists no OpenAI connection"),
            "error": None,
        }
    rows, seen = [], set()
    for item in connections:
        if (
            isinstance(item, dict)
            and item.get("type") == "credential"
            and isinstance(item.get("id"), str)
            and item["id"]
            and isinstance(item.get("label"), str)
            and item["label"]
        ):
            if item["id"] in seen:
                return failed("not_known: OpenCode returned duplicate saved OpenAI credential IDs")
            seen.add(item["id"])
            rows.append({
                "id": item["id"],
                "label": item["label"],
                "method": item.get("method") if item.get("method") in ("oauth", "api", "key") else None,
            })
    first = connections[0]  # the CLI's active marker is index 0; never re-sort or search the list
    if not isinstance(first, dict) or first.get("type") != "credential":
        active = _unknown("not_known: OpenCode's active OpenAI connection is an environment key, not a saved account")
    elif (
        not isinstance(first.get("id"), str)
        or first["id"] not in seen
        or not isinstance(first.get("label"), str)
        or not first["label"]
    ):
        active = _unknown("not_known: OpenCode returned an unusable OpenAI connection record")
    else:
        active = {
            "known": True,
            "status": "ok",
            "credential_id": first["id"],
            "credential_label": first["label"],
            "detail": (
                "first credential connection in OpenCode's public integration list — credential.ts sorts "
                "asc(active, time, id) and integration.ts reverses it, and the CLI labels index 0 (active)"
            ),
        }
    return {
        "available": True,
        "status": "ok" if active["known"] else "not_known",
        "accounts": rows,
        "active": active,
        "error": None,
    }


# @beacon[
#   id=chatgpt-accounts@account_inventory,
#   slice_labels=opc-basic,opc-pane,opc-provider-billing,
#   kind=ast,
#   comment=Joins live public OpenAI connections from GET /api/integration to configured chatgpt-accounts.json bindings by exact credential ID, surfacing any RegistryError explicitly in registry_error without swallowing or exposing paths/secrets.,
# ]
def account_inventory(path: str | Path | None = None, get: Get | None = None) -> dict[str, Any]:
    """Public account rows joined with registry bindings; surfaces missing or invalid registry explicitly."""
    result = native_inventory(get)
    registry: dict[str, Account] | None
    try:
        registry = load_registry(path)
        mapping = "configured"
        registry_error: str | None = None
    except RegistryError as exc:
        registry = None
        mapping = "missing" if exc.code == "missing_registry" else "invalid"
        registry_error = exc.public_detail
    by_id = {a.credential_id: a for a in (registry or {}).values() if a.credential_id}
    for row in result["accounts"]:
        binding = by_id.get(row["id"])
        row["quota"] = {
            "state": "mapped" if binding else mapping if mapping != "configured" else "unmapped",
            "label": binding.label if binding else None,
            "authPresent": binding.auth_path.is_file() if binding else False,
        }
        row["active"] = row["id"] == result["active"]["credential_id"] if result["active"]["known"] else None
    return {**result, "mapping": mapping, "registry_error": registry_error}


def _open_default_room() -> tuple[Any | None, Any | None, str | None]:
    """Open the engine store strictly read-only for R11 exchange reads; report explicit reason when absent/unreadable."""
    from engine.room import Room
    from engine.store import StaleBuildError, Store, StoreError

    try:
        opened = Store.reader(raise_on_stale=True)
    except (StoreError, StaleBuildError, OSError, sqlite3.Error) as exc:
        return None, None, f"{type(exc).__name__}: {exc}"
    return opened, Room.over(opened), None


def _pick_newer(first: dict[str, Any] | None, second: dict[str, Any] | None) -> dict[str, Any] | None:
    if first is None:
        return second
    if second is None:
        return first
    t1 = first.get("ended_at")
    t2 = second.get("ended_at")
    if isinstance(t1, str) and isinstance(t2, str):
        return first if t1 >= t2 else second
    return first if t1 is not None else second


def _account_exchange_evidence(
    room: Any,
    wire_account_id: str,
    *,
    expected_kind: str,
) -> tuple[str, str | None, dict[str, Any] | None, dict[str, Any] | None]:
    """Read newest completed and newest failed R11 proxy_exchanges rows for one wire identity and kind via Room."""
    last_completed: dict[str, Any] | None = None
    last_failed: dict[str, Any] | None = None
    cursor: str | None = None
    while True:
        ans = room.proxy_exchanges_by_account(wire_account_id, limit=200, cursor=cursor)
        if not ans.get("ok"):
            reason = str(ans.get("code") or "room_error")
            detail = ans.get("message")
            return "not_known", f"{reason}: {detail}" if detail else reason, None, None
        for item in ans.get("items") or []:
            if not isinstance(item, dict):
                continue
            if item.get("wire_account_kind") != expected_kind:
                continue
            state = item.get("state")
            if last_completed is None and state == "completed":
                last_completed = {
                    "exchange_id": item.get("exchange_id"),
                    "http_status": item.get("http_status"),
                    "stream_outcome": item.get("stream_outcome"),
                    "requested_model": item.get("requested_model"),
                    "response_model": item.get("response_model"),
                    "ended_at": item.get("ended_at"),
                    "wire_account_kind": item.get("wire_account_kind"),
                    "evidence_kind": "sent_and_answered",
                }
            elif last_failed is None and state == "failed":
                last_failed = {
                    "exchange_id": item.get("exchange_id"),
                    "error_type": item.get("error_type"),
                    "requested_model": item.get("requested_model"),
                    "ended_at": item.get("ended_at"),
                    "wire_account_kind": item.get("wire_account_kind"),
                    "evidence_kind": "sent_and_answered",
                }
            if last_completed is not None and last_failed is not None:
                return "ok", None, last_completed, last_failed
        if not ans.get("has_more"):
            break
        next_cursor = ans.get("next_cursor")
        if not isinstance(next_cursor, str) or not next_cursor:
            raise RuntimeError("Room.proxy_exchanges_by_account returned has_more=True without next_cursor")
        cursor = next_cursor
    if last_completed is None and last_failed is None:
        return "not_known", "no_proxy_exchanges_recorded", None, None
    return "ok", None, last_completed, last_failed


# @beacon[
#   id=chatgpt-accounts@login_evidence,
#   slice_labels=opc-basic,opc-agents-prompts,opc-provider-billing,
#   kind=ast,
#   comment=Keeps three ChatGPT facts strictly separate with zero age thresholds or swallows: (1) live GET /api/integration active selection, (2) Codex auth/quota distinctness (never proving OpenCode inference usability), and (3) direct R11 Room.proxy_exchanges_by_account newest completed and newest failed rows queried strictly by declared chatgpt_account_id and/or opencode_credential_id with wire_account_kind separation and next_cursor pagination.,
# ]
def login_evidence(
    path: str | Path | None = None,
    get: Get | None = None,
    *,
    store: Any = None,
    room: Any = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Return strictly separated live active selection, Codex distinctness, and R11 proxy_exchanges evidence.

    Propagates RegistryError loudly when chatgpt-accounts.json is absent or malformed.
    Reads R11 proxy_exchanges directly via Room without age thresholds or secret decoding,
    keeping ``chatgpt_account_id`` and ``opencode_credential_id`` strictly separated by ``wire_account_kind``.
    """
    del now  # zero age-threshold classification; retained only for pinned caller signature compatibility
    registry = load_registry(path)
    native = native_inventory(get)
    live_active = native["active"]

    owned_store = None
    target_room = room
    store_reason: str | None = None
    if target_room is None:
        if store is not None:
            from engine.room import Room

            target_room = Room.over(store)
        else:
            owned_store, target_room, store_reason = _open_default_room()

    account_rows: list[dict[str, Any]] = []
    store_status = "ok" if target_room is not None else "not_known"
    try:
        for label, account in registry.items():
            active_match: bool | None = (
                None
                if not live_active["known"] or account.credential_id is None
                else account.credential_id == live_active["credential_id"]
            )
            lookups: list[tuple[str, str]] = []
            if account.chatgpt_account_id is not None:
                lookups.append((account.chatgpt_account_id, "chatgpt_account_id"))
            if account.credential_id is not None:
                lookups.append((account.credential_id, "opencode_credential_id"))

            if not lookups:
                ex_status, ex_reason, last_completed, last_failed = (
                    "not_known",
                    "no_account_identity_declared",
                    None,
                    None,
                )
            elif target_room is None:
                ex_status, ex_reason, last_completed, last_failed = (
                    "not_known",
                    store_reason or "engine_store_not_known",
                    None,
                    None,
                )
            else:
                last_completed = None
                last_failed = None
                room_error: str | None = None
                for wire_id, expected_kind in lookups:
                    st, rsn, lc, lf = _account_exchange_evidence(
                        target_room, wire_id, expected_kind=expected_kind
                    )
                    if st == "not_known" and rsn != "no_proxy_exchanges_recorded":
                        room_error = rsn
                        if rsn and rsn.startswith("unknown_coverage"):
                            store_status = "not_known"
                            store_reason = rsn
                        break
                    last_completed = _pick_newer(last_completed, lc)
                    last_failed = _pick_newer(last_failed, lf)
                if room_error is not None:
                    ex_status, ex_reason, last_completed, last_failed = "not_known", room_error, None, None
                elif last_completed is not None or last_failed is not None:
                    ex_status, ex_reason = "ok", None
                elif account.chatgpt_account_id is None:
                    ex_status, ex_reason = "not_known", "chatgpt_account_id_not_declared"
                else:
                    ex_status, ex_reason = "not_known", "no_proxy_exchanges_recorded"
            account_rows.append({
                "label": label,
                "active": active_match,
                "credential_bound": account.credential_id is not None,
                "chatgpt_account_id_declared": account.chatgpt_account_id is not None,
                "codex_auth_present": account.auth_path.is_file(),
                "inference_usability": "not_known",
                "evidence_kind": "sent_and_answered",
                "status": ex_status,
                "reason": ex_reason,
                "last_completed": last_completed,
                "last_failed": last_failed,
                "note": EVIDENCE_NOTE,
            })
    finally:
        if owned_store is not None:
            owned_store.close()

    return {
        "status": "ok" if (live_active["known"] and store_status == "ok") else "not_known",
        "mapping": "configured",
        "live_active": live_active,
        "native_available": native["available"],
        "codex_quota_note": CODEX_QUOTA_NOTE,
        "inference_usability": "not_known",
        "evidence_kind": "sent_and_answered",
        "evidence_note": EVIDENCE_NOTE,
        "exchange_store": {
            "status": store_status,
            "reason": store_reason,
        },
        "accounts": account_rows,
    }


def active_binding(registry: dict[str, Account], active: dict[str, Any]) -> dict[str, Any]:
    """Which configured label is bound to OpenCode's live active credential ID, if any."""
    credential_id = active.get("credential_id") if active.get("known") else None
    label = next(
        (account.label for account in registry.values() if credential_id and account.credential_id == credential_id),
        None,
    )
    return {
        "known": bool(active.get("known")),
        "status": "ok" if active.get("known") else "not_known",
        "credential_id": credential_id,
        "credential_label": active.get("credential_label") if active.get("known") else None,
        "label": label,
        "detail": active.get("detail"),
    }


# @beacon[
#   id=chatgpt-accounts@account_stamp,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Builds every ChatGPT reading's provenance: configured label/credential ID and tri-state live active match from GET /api/integration without claiming cryptographic verification or OpenCode inference usability.,
# ]
def account_stamp(
    account: Account | None = None,
    active: dict[str, Any] | None = None,
    registry: dict[str, Account] | None = None,
    detail: str | None = None,
    binding: str = (
        "configured label → saved OpenCode credential ID; live active state from OpenCode's "
        "public integration list, not a cryptographic provider-identity check"
    ),
    quota_state: str | None = None,
) -> dict[str, Any]:
    """A reading's account provenance: label, credential id and tri-state active flag (True/False/None)."""
    active = active or _unknown(detail or "no live answer")
    bound = active_binding(registry or {}, active)
    if not active.get("known"):
        state = None
        text = detail or f"active account not_known — {active.get('detail') or 'no live answer'}"
    elif account is None:
        state = None
        text = detail or "no configured account was read"
    elif account.credential_id is None:
        state = None
        text = "active match not_known — this entry has no opencode_credential_id" + (
            f"; OpenCode's active credential is {bound['credential_id']}" if bound["credential_id"] else ""
        )
    elif account.credential_id == bound["credential_id"]:
        state = True
        text = f"OpenCode reports credential {account.credential_id} as active"
    else:
        state = False
        text = f"OpenCode's active credential is {bound['credential_id']}"
        text += f" (configured label {bound['label']})" if bound["label"] else " (not a configured label)"
    stamp = {
        "label": account.label if account is not None else None,
        "codex_home": str(account.codex_home) if account is not None else None,
        "opencode_credential_id": account.credential_id if account is not None else None,
        "active": state,
        "active_credential_id": bound["credential_id"],
        "active_credential_label": bound["credential_label"],
        "active_label": bound["label"],
        "detail": text,
        "binding": binding,
    }
    if quota_state is not None:
        stamp["quota_state"] = quota_state
    return stamp


# @beacon[
#   id=chatgpt-accounts@list_accounts,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Lists configured ChatGPT accounts from the fixed registry alongside live GET /api/integration active selection; missing or malformed registry raises RegistryError loudly with zero legacy default.,
# ]
def list_accounts(path: str | Path | None = None, get: Get | None = None) -> dict[str, Any]:
    """The list payload: configured entries, auth.json presence, and OpenCode's live active selection."""
    where = _where(path)
    registry = load_registry(where)
    native = native_inventory(get)
    active = native["active"]
    bound = active_binding(registry, active)
    rows = []
    for account in registry.values():
        rows.append({
            "label": account.label,
            "codex_home": str(account.codex_home),
            "opencode_credential_id": account.credential_id,
            "chatgpt_account_id": account.chatgpt_account_id,
            "auth_present": account.auth_path.is_file(),
            "active": (
                None
                if not active["known"] or account.credential_id is None
                else account.credential_id == bound["credential_id"]
            ),
        })
    return {
        "registry": str(where),
        "configured": True,
        "accounts": rows,
        "native": native,
        "active": {
            "known": bound["known"],
            "status": bound["status"],
            "credential_id": bound["credential_id"],
            "credential_label": bound["credential_label"],
            "label": bound["label"],
            "detail": bound["detail"],
        },
    }
