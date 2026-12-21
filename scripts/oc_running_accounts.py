"""Which pool each open session sits on, and the running JSON envelope (`view --running --json`).

Every session fact comes strictly from Room (`Room.running_sessions()` / `Room.session(S)`):
- `engine` from the Room row (never inferred from a session id prefix);
- Claude and Neon login from `Room.session(S).login` (`not recorded` when null; never a host selector fallback);
- ChatGPT (`openai` provider) follows OpenCode's live active ChatGPT account label (no deadline);
- Single-account coding plans read static `oc_subscriptions.load()` and `config/allocator-providers.json`;
- Neon active-account label in `plan_labels` resolves strictly from Antigravity's native login file matched
  against enabled Neon accounts in `oc_subscriptions.load()` (omitted when not known or unmatched; zero inference).

Every unreadable catalog/registry/account source is reported visibly by name; zero swallows.
"""
from __future__ import annotations

import os
import time
from typing import Any, Mapping


def _provider_row(call_provider: str | None) -> tuple[str | None, dict[str, Any] | None]:
    """(meter id, provider row) for an OpenCode call provider from `config/allocator-providers.json`."""
    from allocator_providers import load_provider_data

    if not call_provider:
        return None, None
    for meter_id, row in load_provider_data()["providers"].items():
        if row.get("call_provider") == call_provider:
            return meter_id, row
    return None, None


def provider_of(session: Any) -> str | None:
    """Provider name from a Room session row's declared model/provider fields."""
    s = session if isinstance(session, Mapping) else {}
    room = s.get("_room") if isinstance(s.get("_room"), Mapping) else s
    if isinstance(room.get("provider"), str) and room.get("provider"):
        return room["provider"]
    model = room.get("model") or s.get("model")
    if isinstance(model, Mapping):
        provider = model.get("provider") or model.get("providerID")
        return str(provider) if provider else None
    if isinstance(model, str) and "/" in model:
        return model.split("/", 1)[0] or None
    return None


def plan_labels(
    path: str | None = None,
    *,
    login_path: str | os.PathLike[str] | None = None,
) -> dict[str, str]:
    """{registry provider: account label} from static `oc_subscriptions.load()`, `allocator_providers`,
    and Antigravity's native active login for Neon (omitted when not known or unmatched).

    Raises visibly on unreadable registry or provider catalog (zero swallows).
    """
    from allocator_providers import load_provider_data
    from oc_subscriptions import _neon_identity_hash, load

    registry = load(path)
    families = {
        meter_id
        for meter_id, row in load_provider_data()["providers"].items()
        if row.get("account_mode") in ("single_account", "single_or_cred")
    }
    labels = {
        account.provider: account.label
        for account in registry.accounts
        if account.provider in families and account.enabled
    }
    neon_accounts = [
        a
        for a in registry.accounts
        if a.provider == "neon" and a.enabled and a.label not in ("host", "unattributed")
    ]
    if neon_accounts:
        from claude_headless.antigravity import login_account

        login_info = login_account(login_path=login_path)
        current_id = login_info.get("identity") if login_info.get("status") == "known" else None
        if isinstance(current_id, str) and current_id:
            for account in neon_accounts:
                cred_id = (account.credentials[0] or {}).get("id") if account.credentials else None
                acct_id = _neon_identity_hash(cred_id) if cred_id else None
                if acct_id is not None and acct_id == current_id:
                    labels["neon"] = account.label
                    break
    return labels


def chatgpt_active_label(get: Any = None) -> tuple[str | None, str | None]:
    """(configured label bound to OpenCode's live active ChatGPT credential, error); zero deadline."""
    from chatgpt_accounts import active_binding, load_registry, opencode_active

    try:
        binding = active_binding(load_registry() or {}, opencode_active(get))
    except Exception as error:
        return None, f"{type(error).__name__}: {str(error)[:160]}"
    if not binding.get("known"):
        return None, binding.get("detail") or "active ChatGPT account not known"
    label = binding.get("label")
    return label, (None if label else "the active ChatGPT credential maps to no configured account")


# @beacon[
#   id=oc-running-accounts@session_pool,
#   slice_labels=opc-basic,opc-addressing,opc-provider-billing,
#   kind=ast,
#   comment=One open session's pool from Room.session fields only: engine from Room (never prefix), Claude/Neon login from Room.session.login (null when not recorded), ChatGPT from live active label, and single-account plans from static oc_subscriptions.load().,
# ]
def session_pool(
    session: Any,
    chatgpt_active: str | None = None,
    plan_labels: Mapping[str, str] | None = None,
) -> tuple[str | None, bool]:
    """(pool, follows_active) for one Room session; unrecorded login/pool returns (None, …)."""
    s = session if isinstance(session, Mapping) else {}
    room = s.get("_room") if isinstance(s.get("_room"), Mapping) else s
    engine = room.get("engine") or s.get("engine")
    if engine in ("claude", "antigravity"):
        login = room.get("login")
        if not isinstance(login, str) or not login.strip():
            return None, False
        family = "claude" if engine == "claude" else "neon"
        return f"{family}:{login.strip()}", False
    if isinstance(room.get("pool"), str) and room.get("pool"):
        return room["pool"], False
    provider = provider_of(s)
    if provider == "openai":
        label = chatgpt_active if isinstance(chatgpt_active, str) and chatgpt_active else None
        return (f"chatgpt:{label}" if label else None), True
    meter_id, spec = _provider_row(provider)
    if spec is None:
        return None, False
    semantics = (spec.get("capabilities") or {}).get("running_account_semantics")
    family = spec.get("subscription_family")
    if semantics == "keep_login":
        return None, False
    if semantics == "follow_active":
        label = chatgpt_active if isinstance(chatgpt_active, str) and chatgpt_active else None
        return (f"{family}:{label}" if label else None), True
    mode = spec.get("account_mode")
    if mode == "credential_key":
        return family, False
    label = plan_labels.get(meter_id) if isinstance(plan_labels, Mapping) and meter_id else None
    if mode == "single_or_cred":
        return (f"{meter_id}:{label}" if label else family), False
    if mode == "single_account":
        return (f"{meter_id}:{label}" if label else None), False
    return None, False


def pool_map(
    sessions: Any,
    chatgpt_active: str | None = None,
    plan_labels: Mapping[str, str] | None = None,
) -> dict[str, tuple[str | None, bool]]:
    """{sid: (pool, follows_active)} for every Room session."""
    return {
        s["id"]: session_pool(s, chatgpt_active, plan_labels)
        for s in sessions
        if isinstance(s, Mapping) and s.get("id")
    }


def resolve_pool_context(
    get: Any = None,
    *,
    subscriptions_path: str | None = None,
    login_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Read active ChatGPT label and static subscriptions plan labels; surface any failure by name."""
    active, chatgpt_error = chatgpt_active_label(get)
    try:
        labels = (
            plan_labels(subscriptions_path)
            if login_path is None
            else plan_labels(subscriptions_path, login_path=login_path)
        )
        labels_error = None
    except Exception as error:
        labels = {}
        labels_error = f"subscriptions_unreadable ({type(error).__name__}): {error}"
    return {
        "chatgpt_active": active,
        "chatgpt_error": chatgpt_error,
        "plan_labels": labels,
        "labels_error": labels_error,
    }


def accounts_block(entries: Any) -> dict[str, dict[str, list[str]]]:
    """{pool: {role: [sids]}} for every session whose pool is recorded, sorted stably."""
    block: dict[str, dict[str, list[str]]] = {}
    for row in entries:
        pool = row.get("pool")
        if not pool:
            continue
        roles = block.setdefault(pool, {})
        roles.setdefault(row.get("role") or "session", []).append(row["sid"])
    return {
        pool: {role: sorted(sids) for role, sids in sorted(roles.items())}
        for pool, roles in sorted(block.items())
    }


def error_envelope(message: str, now_ms: int | None = None) -> dict[str, Any]:
    """Explicit failure envelope: nothing running is claimed, and the error travels by name."""
    return {
        "schemaVersion": 1,
        "mode": "running",
        "asOf": now_ms if now_ms is not None else int(time.time() * 1000),
        "status": "error",
        "notes": [],
        "sessions": [],
        "accounts": {},
        "managers_active": 0,
        "chatgpt_active": None,
        "error": message,
    }


# @beacon[
#   id=oc-running-accounts@build_running_json,
#   slice_labels=opc-basic,opc-addressing,opc-provider-billing,
#   kind=ast,
#   comment=Project open Room sessions into the running JSON envelope strictly from Room.session fields (engine, role, shows, login, model, context_tokens) plus static subscriptions and active ChatGPT label.,
# ]
def build_running_json(
    sessions: Any,
    notes: Any = (),
    pools: Mapping[str, tuple[str | None, bool]] | None = None,
    context: Mapping[str, Any] | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Build the `view --running --json` envelope from Room session rows."""
    row_list = [s for s in sessions if isinstance(s, Mapping) and s.get("id")]
    ctx = dict(context) if context is not None else resolve_pool_context()
    resolved_pools = (
        dict(pools)
        if pools is not None
        else pool_map(
            row_list,
            chatgpt_active=ctx.get("chatgpt_active"),
            plan_labels=ctx.get("plan_labels"),
        )
    )
    out_notes = list(notes)
    if ctx.get("chatgpt_error"):
        out_notes.append(f"active ChatGPT account not known: {ctx['chatgpt_error']}; chatgpt pools stay null")
    if ctx.get("labels_error"):
        out_notes.append(f"{ctx['labels_error']}; plan pools stay null")
    degraded = bool(ctx.get("chatgpt_error") or ctx.get("labels_error") or notes)

    out_rows: list[dict[str, Any]] = []
    managers = 0
    for s in sorted(row_list, key=lambda r: str(r["id"])):
        sid = str(s["id"])
        role = str(s.get("role") or "not recorded")
        is_manager = role == "manager"
        if is_manager:
            managers += 1
        engine = s.get("engine") or "not recorded"
        login = s.get("login")
        pool, follows_active = resolved_pools.get(sid, (None, False))
        program = s.get("program")
        row: dict[str, Any] = {
            "sid": sid,
            "engine": engine,
            "backend": engine,
            "shows": s.get("shows") or "not known",
            "status": s.get("shows") or "not known",
            "process": s.get("process") or "not known",
            "manager": is_manager,
            "owner_kind": "program" if program else ("manager" if is_manager else "standalone"),
            "owner": program or (sid if is_manager else None),
            "role": role,
            "model": s.get("model"),
            "provider": provider_of(s),
            "login": login if isinstance(login, str) and login.strip() else "not recorded",
            "title": s.get("label") or None,
            "pool": pool,
        }
        if follows_active:
            row["follows_active"] = True
        if program:
            row["program"] = program
        if s.get("parent"):
            row["parent"] = s["parent"]
        if s.get("socket"):
            row["socket"] = s["socket"]
        started = s.get("started_at")
        if isinstance(started, (int, float)) and not isinstance(started, bool):
            row["started_at"] = int(started * 1000) if started < 1e11 else int(started)
        if isinstance(s.get("context_tokens"), int) and not isinstance(s.get("context_tokens"), bool):
            row["context_tokens"] = s["context_tokens"]
        if isinstance(s.get("context_window"), int) and not isinstance(s.get("context_window"), bool):
            row["context_window"] = s["context_window"]
        out_rows.append(row)

    out_rows.sort(key=lambda r: (r.get("program") or "~", r["sid"]))
    return {
        "schemaVersion": 1,
        "mode": "running",
        "asOf": now_ms if now_ms is not None else int(time.time() * 1000),
        "status": "partial" if degraded else "ok",
        "notes": out_notes,
        "error": None,
        "sessions": out_rows,
        "accounts": accounts_block(out_rows),
        "managers_active": managers,
        "chatgpt_active": ctx.get("chatgpt_active"),
    }
