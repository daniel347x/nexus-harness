# Provider policy, live meters, ChatGPT/Grok acts (`R11`/`R18`/`R19`), and exact-id pricing

**Beacon tag:** `opc-provider-billing`.
**Related diagrams:** [Claude seats](opc-claude-seats.md) (`opc-claude-seats`), [seat allocator](opc-allocator.md) (`opc-allocator`), [DeepSeek pool choice](opc-pool-choice.md) (`opc-pool-choice`), [usage store](opc-usage-store.md) (`opc-usage-store`), [Neon usage](opc-neon-usage.md) (`opc-neon-usage`), [proxy and plugins](opc-proxy-plugins.md) (`opc-proxy-plugins`).
**Status:** Drafted against locked Destination 2 contracts at `d2/part2 @ 51fe65433` (tree `2d81d715f86ea29a8df7520d7019a8fa7fcab99d`): F1+F3 LOCK `[ap:8F4HCI]`, Unit 6 LOCK `[ap:HC042L]`, Unit 9 LOCK `[ap:NDZTU4]`, and Dan `[ap:V2O808]`/`[ap:IKW9NE]`/`[ap:HAOAN5]`/`[ap:IS1M0D]`. Pending `10d` final source-edge check against merged `d2/part2` tip.

All subscription meters read directly from their provider at the act with zero local meter cache, zero read-time renewal, and zero per-call OpenCode login-note plugin. ChatGPT wire attribution lives in the payload proxy's `R11` `proxy_exchanges` table (`wire_account_id = NULL` on non-ChatGPT routes per Dan `[ap:V2O808]`/`[ap:IKW9NE]`/`[ap:HAOAN5]`).

## 1. Live provider meters, `R11` proxy billing ledger, `R18`/`R19` acts, and exact-id catalog pricing

```mermaid
flowchart TB
    subgraph CONFIG["Static Provider & Pricing Authority"]
        PROV["config/allocator-providers.json<br/>exact model_entry · call_families · background_work · routes<br/>(zero defaults/conversions · zero per-call login-note booleans)"]
        PRICE["resolve_catalog_cost(model_id)<br/>exact-id pricing lookup ONLY<br/>(zero -fast stripping or dated-family proxies)"]
        ENROLL["oc_subscriptions.enroll (R16)<br/>atomic write under registry directory lock<br/>(zero synthetic accounts or compat discovery)"]
    end

    subgraph METERS["Direct Provider Meters (Read at the Act · Zero Cache / Wake / Flock)"]
        CL_M["Claude: _read_claude_usage<br/>one in-memory token -> bound usage + profile<br/>(account.uuid / organization.uuid scope check;<br/>zero annual meter · zero quota_frames)"]
        DS_M["DeepSeek 4 pools + Z.ai + Kimi (R17)<br/>oc_usage_{go,ollama,cmdcode,opendesign,zai,kimi}<br/>direct fetch via oc_usage_api.read_provider"]
        GK_M["Grok meter + R19 refresh<br/>oc_usage_grok.refresh (oc.sh usage --provider grok --renew)<br/>dispatches one M1 session, reads durable OpenCode message record"]
        AG_M["Antigravity (Neon): agy usage --json<br/>live meter read at act (opc-neon-usage.md)"]
        OR_M["OpenRouter cash: DEFERRED / CLOSED at C7 ([ap:IS1M0D])<br/>cash_route_closed in force; optional post-C7 return"]
    end

    subgraph PROXY_R11["ChatGPT R11 Proxy Ledger & R18 Account Switch"]
        PX["Payload Proxy (Unit 3, oc-payload-proxy.service)<br/>writes one proxy_exchanges row per forwarded request"]
        R11[("engine.sqlite3 · proxy module<br/>proxy_exchanges (R11)<br/>ChatGPT wire_account_id recorded;<br/>wire_account_id = NULL on non-ChatGPT routes")]
        R18["oc_chatgpt_accounts.use_account (R18)<br/>dispatches one M1 session via U2-P5,<br/>reads durable OpenCode message record + provider.auth<br/>woken by event feed (reopen -> server.connected on close);<br/>honest 'not known' uncertainty contract (no unproved auto-switch-back)"]
    end

    subgraph DISP["Read-Only Displays & Usage Ledger"]
        OUT["oc.sh posture · oc.sh usage · oc.sh chatgpt_accounts<br/>usage_db_login.py -> usage.sqlite (opc-usage-store.md)"]
    end

    PROV --> METERS
    PROV --> PRICE
    ENROLL --> METERS
    PX --> R11
    R11 --> R18
    R11 --> OUT
    METERS --> OUT
    PRICE --> OUT
```

## 2. Retired billing and readiness mechanisms (`[ap:HAOAN5]`, `[ap:V2O808]`, `[ap:IKW9NE]`, Unit 6 LOCK)

- **Deleted per-call non-ChatGPT login recording (`[ap:HAOAN5]` Item 6b):** the OpenCode per-call login-note plugin, its daily JSONL folder, and its provider booleans are deleted whole (`wire_account_id = NULL` / `not recorded` on non-ChatGPT routes; Grok keeps its subscription meter and `R19` `--renew`).
- **Deleted Claude/ChatGPT/meter side machinery:** annual Claude meter and `setup-token` enrollment, `quota_frames`, `chatgpt_readiness.py`, `chatgpt-switch.sqlite3`, `oc_usage_wake.py`, derived bands, `defaults`/`conversions`, `oc_subscriptions.attach_pace`, and read-time meter renewals (`--wake`/`--refresh`).
