"""Which pool each running session sits on, and the in-flight accounts block (`view --running --json`).

Pool names are the seat allocator's vocabulary: `claude:<login>`, `chatgpt:<label>`, `kimi:main`,
`zai:main`, `grok:main`, `go`, `openrouter`. A pool is evidence, never a guess:

- Claude and Neon: the login is the public account label Room projects for that session.
  A row without an account leaves the pool null, never borrowing the new-work selector.
- ChatGPT (`openai` provider): a running session has no login of its own — it follows the active
  account at its next credential resolution — so its pool is the active account and the row is
  marked `follows_active: true` (the catalog's `running_account_semantics: follow_active`).
- The single-account coding plans: the family comes from the session's model provider id, the
  label from the subscriptions registry; a pool whose account never varies is named bare
  (`go`, `openrouter`), its account never changing the pool.

Every provider fact here comes from `config/allocator-providers.json` through `allocator_providers`:
no provider or family table lives in this module. Anything unmapped stays null; the envelope's
notes say what was unknown and why. No model call and no credential read: the ChatGPT active label
comes from OpenCode's public integration list, and the Claude new-work default from the local selector.
"""
from __future__ import annotations

def _provider_row(call_provider: str | None) -> tuple[str | None, dict | None]:
    """(meter id, provider row) for an OpenCode call provider, read from the one provider catalog."""
    from allocator_providers import load_provider_data
    if not call_provider:
        return None, None
    for meter_id, row in load_provider_data()["providers"].items():
        if row.get("call_provider") == call_provider:
            return meter_id, row
    return None, None


def claude_default_label() -> str | None:
    """The login label new Claude work will land on; None when unreadable (never a guess)."""
    try:
        from claude_headless.accounts import selected_account
        return selected_account().get("label") or None
    except Exception:  # noqa: BLE001 — an unreadable selector is unknown, never a guessed login
        return None


def provider_of(session) -> str | None:
    """The provider on the supplied Room row, with the existing inventory presenter spelling supported."""
    s = session if isinstance(session, dict) else {}
    room = s.get("_room") if isinstance(s.get("_room"), dict) else s
    if "provider" in room:
        return room.get("provider")
    md = s.get("metadata") if isinstance(s.get("metadata"), dict) else {}
    model = s.get("model") or md.get("model")
    if isinstance(model, dict):
        provider = model.get("provider", model.get("providerID"))
        return str(provider) if provider else None
    if isinstance(model, str) and "/" in model:
        return model.split("/", 1)[0] or None
    return None


def plan_labels(path=None) -> dict | None:
    """{registry provider: account label} for the single-account and single-or-credential plan families and enrolled Neon; None when unreadable."""
    try:
        from allocator_providers import load_provider_data
        from oc_subscriptions import load
        registry = load(path)
        families = {meter_id for meter_id, row in load_provider_data()["providers"].items()
                    if row["account_mode"] in ("single_account", "single_or_cred")}
    except Exception:  # noqa: BLE001 — an unreadable registry or catalog is unknown labels, never guessed ones
        return None
    labels = {account.provider: account.label for account in registry.accounts
              if account.provider in families and account.enabled}
    neon_accounts = [a for a in registry.accounts
                     if a.provider == "neon" and a.enabled and a.label not in ("host", "unattributed")]
    if neon_accounts:
        declared = [a for a in neon_accounts if (getattr(a, "settings", None) or {}).get("selected_at")]
        chosen = (max(declared, key=lambda a: a.settings["selected_at"])
                  if declared else (neon_accounts[0] if len(neon_accounts) == 1 else None))
        if chosen is not None:
            labels["neon"] = chosen.label
    return labels or None


def chatgpt_active_label(get=None, timeout=10) -> tuple[str | None, str | None]:
    """(configured label bound to OpenCode's live active ChatGPT credential, error); no model turn."""
    try:
        from chatgpt_accounts import active_binding, load_registry, opencode_active
        binding = active_binding(load_registry() or {}, opencode_active(get, timeout))
    except Exception as error:  # noqa: BLE001 — an unreadable active account is unknown, not a guess
        return None, str(error)[:160]
    if not binding.get("known"):
        return None, binding.get("detail") or "active ChatGPT account UNKNOWN"
    return binding.get("label"), None if binding.get("label") else \
        "the active ChatGPT credential maps to no configured account"


# @beacon[
#   id=oc-running-accounts@session_pool,
#   slice_labels=opc-basic,opc-addressing,opc-provider-billing,
#   kind=ast,
#   comment=One running session's pool from Room-projected public account and provider facts only: Claude and Neon retain their stamped login, ChatGPT follows the permitted global active label, and single-account plans use the one subscriptions registry. Missing session account evidence stays null without a host lookup or selector fallback.,
# ]
def session_pool(session, chatgpt_active=None, plan_labels=None) -> tuple[str | None, bool]:
    """(pool, follows_active) for one session; unknown pools are (None, …), never a guess."""
    from engine.meta.rules import backend_of
    s = session if isinstance(session, dict) else {}
    room = s.get("_room") if isinstance(s.get("_room"), dict) else s
    sid = str(s.get("id") or "")
    md = s.get("metadata") if isinstance(s.get("metadata"), dict) else {}
    backend = s.get("backend") or md.get("backend") or (backend_of(sid) if sid else None)
    if backend in ("claude", "antigravity"):
        account = room.get("account")
        label = account.get("label") if isinstance(account, dict) else None
        family = "claude" if backend == "claude" else "neon"
        return (f"{family}:{label}" if label else None), False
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
    label = plan_labels.get(meter_id) if isinstance(plan_labels, dict) else None
    if mode == "single_or_cred":
        return (f"{meter_id}:{label}" if label else family), False
    if mode == "single_account":
        return (f"{meter_id}:{label}" if label else None), False
    return None, False


def pool_map(sessions, chatgpt_active=None, plan_labels=None) -> dict:
    """{sid: (pool, follows_active)} for every session, one shared derivation for text and JSON."""
    return {s["id"]: session_pool(s, chatgpt_active, plan_labels)
            for s in sessions if isinstance(s, dict) and s.get("id")}


def resolve_pool_context(get=None) -> dict:
    """One shared read set for the pool derivation: active ChatGPT label, registry plan labels.

    Every failure is carried as an *_error string for the envelope's notes; nothing raises."""
    active, chatgpt_error = chatgpt_active_label(get)
    labels, labels_error = plan_labels(), None
    if labels is None:
        labels, labels_error = {}, "subscriptions registry unreadable or empty"
    return {"chatgpt_active": active, "chatgpt_error": chatgpt_error,
            "plan_labels": labels, "labels_error": labels_error}


def accounts_block(entries) -> dict:
    """{pool: {seat role: [sids]}} for every session whose pool is known, sorted for a stable read."""
    block: dict[str, dict[str, list[str]]] = {}
    for row in entries:
        pool = row.get("pool")
        if not pool:
            continue
        roles = block.setdefault(pool, {})
        roles.setdefault(row.get("seat_role") or row.get("role") or "session", []).append(row["sid"])
    return {pool: {role: sorted(sids) for role, sids in sorted(roles.items())}
            for pool, roles in sorted(block.items())}


def error_envelope(message: str, now_ms=None) -> dict:
    """The one explicit failure envelope: nothing running is claimed, the reason travels in `error`."""
    import time
    return {"schemaVersion": 1, "mode": "running", "asOf": now_ms if now_ms is not None else int(time.time() * 1000),
            "status": "error", "notes": [], "sessions": [], "accounts": {}, "managers_active": 0,
            "claude_default_for_new_work": None, "chatgpt_active": None, "error": message}


# @beacon[
#   id=oc-running-accounts@build_running_json,
#   slice_labels=opc-basic,opc-addressing,opc-provider-billing,
#   kind=ast,
#   comment=Project only active Room sessions into the running JSON envelope with typed provider model agent account role and timestamps. No usage database or host-record reader remains; unknown context is omitted and the three permitted global account/config seams remain separate from session authority.,
# ]
def build_running_json(inventory, active, notes=(), pools=None, context=None, now_ms=None) -> dict:
    """The `view --running --json` envelope from one `oc_running.collect_running` observation.

    `inventory` is the collection's ViewEntries over Room rows. `context` holds only the permitted global
    account/config facts, and `pools` can inject that pure attribution. Manager conversations remain included
    and counted. Unknown session values never trigger another reader."""
    import time

    from engine.meta.rules import backend_of
    from oc_running import session_role

    owners = inventory.owners
    context = context if context is not None else resolve_pool_context()
    pools = pools if pools is not None else pool_map(
        (inventory.by_id[sid] for sid in active if sid in inventory.by_id),
        chatgpt_active=context.get("chatgpt_active"), plan_labels=context.get("plan_labels"))
    collection_notes = list(notes)
    notes = list(collection_notes)
    for note in (context.get("chatgpt_error") and
                 f"active ChatGPT account unknown: {context['chatgpt_error']}; chatgpt pools stay null",
                 context.get("labels_error") and
                 f"{context['labels_error']}; kimi/zai/grok pools stay null"):
        if note:
            notes.append(note)
    # Unknown optional session facts are normal; unreadable authority is explicit degradation.
    degraded = bool(context.get("chatgpt_error")) or bool(context.get("labels_error")) \
        or bool(collection_notes)

    rows, managers = [], 0
    for sid in sorted(active):
        session = inventory.by_id.get(sid) or {}
        room = session.get("_room") if isinstance(session.get("_room"), dict) else session
        state = active.get(sid)
        status = state.get("type") if isinstance(state, dict) and state.get("type") else "active"
        manager = owners.is_manager_conversation(sid)
        managers += manager
        owner = owners.owner(sid)
        pool, follows_active = pools.get(sid, (None, False))
        row = {"sid": sid, "backend": backend_of(sid), "status": status,
               "manager": manager, "owner_kind": owner.kind or None, "owner": owner.identity or None,
               "owner_evidence": owner.evidence or None,
               "role": "manager" if manager else session_role(inventory, sid, session),
                "agent": room.get("agent"), "model": room.get("model"), "provider": provider_of(session),
               "title": session.get("title") or None, "pool": pool}
        if follows_active:
            row["follows_active"] = True
        if owner.kind == "program":
            row["program"] = owner.identity
        if session.get("parentID"):
            row["parent"] = session["parentID"]
        seat_role = room.get("seat_role_id") or room.get("role")
        if seat_role:
            row["seat_role"] = seat_role
        for source, target in (("created", "started_at"), ("recency", "recency")):
            value = room.get(source)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                row[target] = int(value * 1000) if target == "started_at" else value
        # OpenCode has no Room context witness: omit it rather than borrowing a stale usage row.
        context_reading = room.get("context")
        if (row["backend"] != "opencode" and isinstance(context_reading, dict)
                and context_reading.get("state") == "measured"
                and isinstance(context_reading.get("occupancy_tokens"), (int, float))):
            row["context_tokens"] = context_reading["occupancy_tokens"]
        rows.append(row)
    rows.sort(key=lambda r: (r.get("owner") or "~", r["sid"]))
    return {"schemaVersion": 1, "mode": "running",
            "asOf": now_ms if now_ms is not None else int(time.time() * 1000),
            "status": "partial" if degraded else "ok", "notes": notes, "error": None,
            "sessions": rows, "accounts": accounts_block(rows), "managers_active": managers,
            "claude_default_for_new_work": claude_default_label(),
            "chatgpt_active": context.get("chatgpt_active")}
