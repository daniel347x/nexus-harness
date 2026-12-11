"""Which pool each running session sits on, and the in-flight accounts block (`view --running --json`).

Pool names are the seat allocator's vocabulary: `claude:<login>`, `chatgpt:<label>`, `kimi:main`,
`zai:main`, `grok:main`, `go`, `openrouter`. A pool is evidence, never a guess:

- Claude: the login is the one the session's own host record carries (the same records the host
  aggregates into `claude_accounts status --json`'s `running_accounts`). A record without an
  account, or an unavailable host, leaves the pool null.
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

import sqlite3
from pathlib import Path

from usage_db_store import DEFAULT_DB

USAGE_FIELDS = "seat_role/agent/started_at/last_call_at/context_tokens"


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
    """The session model's OpenCode provider id: the model dict's providerID, or a string's prefix."""
    s = session if isinstance(session, dict) else {}
    md = s.get("metadata") if isinstance(s.get("metadata"), dict) else {}
    model = s.get("model") or md.get("model")
    if isinstance(model, dict):
        provider = model.get("providerID")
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


def claude_login(sid, records_lookup) -> str | None:
    """The login the host record for this Claude session carries; None when the host cannot say."""
    record = records_lookup(sid) if callable(records_lookup) else None
    account = record.get("account") if isinstance(record, dict) else None
    label = account.get("label") if isinstance(account, dict) else None
    return str(label) if label else None


# @beacon[
#   id=oc-running-accounts@session_pool,
#   slice_labels=opc-basic,opc-addressing,opc-provider-billing,
#   kind=ast,
#   comment=One session's pool and follows_active from evidence only across all three backends: Claude logins from the host record, Antigravity/Neon from configured neon plan_labels (else None, follows_active=False), ChatGPT from the live active account, and every OpenCode model provider resolved through its row in config/allocator-providers.json (keep_login, follow_active, credential-key and single-account semantics) with the label from the plan labels.,
# ]
def session_pool(session, records_lookup, chatgpt_active=None, plan_labels=None) -> tuple[str | None, bool]:
    """(pool, follows_active) for one session; unknown pools are (None, …), never a guess."""
    from engine.meta.rules import backend_of
    s = session if isinstance(session, dict) else {}
    sid = str(s.get("id") or "")
    md = s.get("metadata") if isinstance(s.get("metadata"), dict) else {}
    backend = s.get("backend") or md.get("backend") or (backend_of(sid) if sid else None)
    if backend == "claude":
        label = claude_login(sid, records_lookup)
        return (f"claude:{label}" if label else None), False
    if backend == "antigravity":
        label = (plan_labels or {}).get("neon")
        return (f"neon:{label}" if label else None), False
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


def pool_map(sessions, records_lookup, chatgpt_active=None, plan_labels=None) -> dict:
    """{sid: (pool, follows_active)} for every session, one shared derivation for text and JSON."""
    return {s["id"]: session_pool(s, records_lookup, chatgpt_active, plan_labels)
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


# @beacon[
#   id=oc-running-accounts@usage_facts,
#   slice_labels=opc-basic,opc-provider-billing,opc-usage-store,
#   kind=ast,
#   comment=Read-only usage-ledger lookup for running sessions: classified seat_role plus first_call, last_call and the newest recorded context_tokens per session; no rows for the running sessions is normal (the build runs every 15 minutes) and informational, while an unreadable database is degraded — both stay honest notes, never manufactured fields.,
# ]
def usage_facts(sids, db=None) -> tuple[dict, str | None, bool]:
    """(facts, note, degraded) from the usage database: {sid: {seat_role, agent, started_at,
    last_call_at, context_tokens}}.

    Epoch fields are UTC seconds as stored. A session the database does not know, or a field it has
    no value for, is simply absent — the caller omits it, never zeroes it. `degraded` True means the
    database itself was unreadable (the envelope's status may say partial); absent rows are normal
    enrichment gaps and are not degradation."""
    wanted = sorted({sid for sid in sids if sid})
    if not wanted:
        return {}, None, False
    try:
        con = sqlite3.connect(f"file:{Path(db or DEFAULT_DB).expanduser()}?mode=ro", uri=True, timeout=2)
        con.row_factory = sqlite3.Row
    except (OSError, sqlite3.Error) as error:
        return {}, f"usage database unavailable ({str(error)[:80]}); {USAGE_FIELDS} omitted", True
    try:
        marks = ",".join("?" for _ in wanted)
        rows = con.execute(
            f"SELECT s.id, s.seat_role, s.agent, s.first_call, s.last_call,"
            f" (SELECT c.context_tokens FROM calls c WHERE c.session_id = s.id"
            f"  AND c.context_tokens IS NOT NULL ORDER BY c.timestamp DESC LIMIT 1) AS context_tokens"
            f" FROM sessions s WHERE s.id IN ({marks})", wanted).fetchall()
    except sqlite3.Error as error:
        return {}, f"usage database unavailable ({str(error)[:80]}); {USAGE_FIELDS} omitted", True
    finally:
        con.close()
    facts = {}
    for row in rows:
        item = {}
        if row["seat_role"]:
            item["seat_role"] = row["seat_role"]
        if row["agent"]:
            item["agent"] = row["agent"]
        if row["first_call"]:
            item["started_at"] = row["first_call"]
        if row["last_call"]:
            item["last_call_at"] = row["last_call"]
        if row["context_tokens"]:
            item["context_tokens"] = row["context_tokens"]
        if item:
            facts[row["id"]] = item
    if not facts:
        return {}, f"the usage database has no rows for the running sessions; {USAGE_FIELDS} omitted", False
    return facts, None, False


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
#   comment=Projects 3-backend collect_running into the view --running --json envelope with pool, usage-ledger fields, and accounts block; derives backend across Claude, Antigravity/Neon, and OpenCode via engine.meta.rules.backend_of.,
# ]
def build_running_json(inventory, active, notes=(), pools=None, context=None, db=None, records_lookup=None,
                       now_ms=None) -> dict:
    """The `view --running --json` envelope from one `oc_running.collect_running` observation.

    `inventory` is the collection's ViewEntries (owners, session rows); `context` (default: one
    fresh `resolve_pool_context`), `pools` and `records_lookup` (default: oc_claude_view.host_record)
    keep the derivation injectable for tests. Manager conversations are included here — the text
    view's omission and its count line are unchanged."""
    import time

    from engine.meta.rules import backend_of
    from oc_claude_view import host_record
    from oc_running import session_role

    owners = inventory.owners
    context = context if context is not None else resolve_pool_context()
    pools = pools if pools is not None else pool_map(inventory.by_id.values(),
                                                     records_lookup or host_record,
                                                     chatgpt_active=context.get("chatgpt_active"),
                                                     plan_labels=context.get("plan_labels"))
    facts, usage_note, usage_degraded = usage_facts(set(active), db=db)
    collection_notes = list(notes)
    notes = list(collection_notes)
    for note in (usage_note, context.get("chatgpt_error") and
                 f"active ChatGPT account unknown: {context['chatgpt_error']}; chatgpt pools stay null",
                 context.get("labels_error") and
                 f"{context['labels_error']}; kimi/zai/grok pools stay null"):
        if note:
            notes.append(note)
    # Degradation is a source being down (collection notes, unreadable usage database, unknown ChatGPT
    # active account or registry); the usage ledger simply lacking rows for live sessions is normal.
    degraded = usage_degraded or bool(context.get("chatgpt_error")) or bool(context.get("labels_error")) \
        or bool(collection_notes)

    rows, managers = [], 0
    for sid in sorted(active):
        session = inventory.by_id.get(sid) or {}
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
               "agent": session.get("agent") or None, "model": session.get("model") or None,
               "title": session.get("title") or None, "pool": pool}
        if follows_active:
            row["follows_active"] = True
        if owner.kind == "program":
            row["program"] = owner.identity
        if session.get("parentID"):
            row["parent"] = session["parentID"]
        known = facts.get(sid) or {}
        seat_role = (session.get("metadata") or {}).get("seat_role") if isinstance(session.get("metadata"), dict) \
            else None
        seat_role = seat_role or known.get("seat_role")
        if seat_role:
            row["seat_role"] = seat_role
        if not row["agent"] and known.get("agent"):
            row["agent"] = known["agent"]
        if known.get("started_at"):
            row["started_at"] = int(known["started_at"] * 1000)
        if known.get("last_call_at"):
            row["last_call_at"] = int(known["last_call_at"] * 1000)
        if known.get("context_tokens"):
            row["context_tokens"] = known["context_tokens"]
        rows.append(row)
    rows.sort(key=lambda r: (r.get("owner") or "~", r["sid"]))
    return {"schemaVersion": 1, "mode": "running",
            "asOf": now_ms if now_ms is not None else int(time.time() * 1000),
            "status": "partial" if degraded else "ok", "notes": notes, "error": None,
            "sessions": rows, "accounts": accounts_block(rows), "managers_active": managers,
            "claude_default_for_new_work": claude_default_label(),
            "chatgpt_active": context.get("chatgpt_active")}
