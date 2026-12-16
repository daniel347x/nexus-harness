# Provider policy, live meters, `proxy_exchanges` (`R11`), OpenRouter preflight, and exact-id pricing

**Beacon tag:** `opc-provider-billing`.
**Related diagrams:** [Claude seats](opc-claude-seats.md) (`opc-claude-seats`), [seat allocator](opc-allocator.md) (`opc-allocator`), [DeepSeek pool choice](opc-pool-choice.md) (`opc-pool-choice`), [usage store](opc-usage-store.md) (`opc-usage-store`), [Neon usage](opc-neon-usage.md) (`opc-neon-usage`), [proxy and plugins](opc-proxy-plugins.md) (`opc-proxy-plugins`).
**Status:** Reconciled against joined `346e1db56` source (`scripts/engine/proxy/{schema,store}.py` H3 `f07634bdb`, `proxy/oc_payload_proxy.py`, `scripts/engine/alloc/fillers.py` A5 `e39ba7580`, `scripts/allocator_providers.py`, `config/allocator-providers.json`, `scripts/oc_seat_posture.py`, `[ap:95BZJ7]` & `[ap:HAOAN5]` removals). Consumer-pending for `10d`: `A3`/`A4` provider/ChatGPT/Grok adapter cleanup and retirement of legacy wake/readiness modules.

All subscription meters read directly from their provider at the act with zero local meter cache, zero read-time renewal, and zero per-call OpenCode login-note plugin (`[ap:HAOAN5]`). Wire-level billing attribution lives in the payload proxy's `proxy_exchanges` table in `engine.sqlite3` (`Store.write("proxy")`, H3), with `wire_account_id = NULL` on non-attributed routes. Removed ChatGPT verification-turn machinery (`[ap:95BZJ7]`) does not exist.

## 1. Live provider meters, `proxy_exchanges` (`R11`), Desk D-368 OpenRouter gate, and exact-id pricing

```mermaid
flowchart TB
    subgraph CONFIG["Static Provider & Pricing Authority"]
        PROV["config/allocator-providers.json + scripts/allocator_providers.py<br/>exact model_entry · call_families · background_work · pool_start_gate ·<br/>route_providers · extract_structured_refusal_code"]
        PRICE["allocator_providers.resolve_catalog_cost(model_id)<br/>exact-id pricing lookup ONLY<br/>(zero -fast stripping or dated-family proxies)"]
        ENROLL["oc_subscriptions.enroll (R16)<br/>atomic write under registry directory lock<br/>(A3/A4 adapter cleanup pending 10d)"]
    end

    subgraph METERS["Direct Provider Meters (Read at the Act · A3/A4 Cleanup Pending 10d)"]
        CL_M["Claude: one in-memory token -> bound usage + profile<br/>(account.uuid / organization.uuid scope check;<br/>zero annual meter · zero quota_frames)"]
        DS_M["DeepSeek 4 pools + Z.ai + Kimi (R17 pool_start_gate)<br/>oc_usage_{go,ollama,cmdcode,opendesign,zai,kimi}<br/>direct fetch via oc_usage_api"]
        GK_M["Grok subscription meter (oc_usage_grok.py)<br/>(zero per-call non-ChatGPT login-note JSONL)"]
        AG_M["Antigravity (Neon): agy usage --json<br/>live meter read at act (opc-neon-usage.md)"]
        OR_M["OpenRouter cash: CLOSED at C7 (cash_route_closed [ap:IS1M0D])<br/>F3 X1 gate ready if reopened: read_openrouter_preflight +<br/>evaluate_openrouter_admission (5-step Desk D-368 check vs<br/>scripts/.oc_config.json openrouter_min_remaining_usd)"]
    end

    subgraph PROXY_R11["Payload Proxy Ledger · H3 (engine/proxy/{schema,store}.py)"]
        PX["oc-payload-proxy.service (proxy/oc_payload_proxy.py, :4097)<br/>strips inbound credential headers · unique e-<uuid4> exchange_id<br/>plain INSERT 'forwarded' -> CAS 'completed' | 'failed'"]
        R11[("engine.sqlite3 · proxy module (v1)<br/>proxy_exchanges (13 cols · 3 proxy_* indexes)<br/>wire_account_kind: chatgpt_account_id | opencode_credential_id | NULL<br/>stream_outcome: normal_end | read_error | write_error | unknown<br/>pruned via scripts/.oc_config.json proxy_exchange_retention_days")]
    end

    subgraph DISP["Read-Only Displays & Usage Ledger"]
        OUT["Room.proxy_exchanges · Room.proxy_exchanges_by_account<br/>oc.sh posture · oc.sh usage · usage_db_login.py & usage_db_refusals.py<br/>-> usage.sqlite (opc-usage-store.md)"]
    end

    PROV --> METERS
    PROV --> PRICE
    ENROLL --> METERS
    PX -->|"Store.write('proxy')"| R11
    R11 --> OUT
    METERS --> OUT
    PRICE --> OUT
```

## 2. Retired billing and readiness mechanisms (`[ap:95BZJ7]`, `[ap:HAOAN5]`, `[ap:V2O808]`, `[ap:IKW9NE]`)

- **Removed per-call non-ChatGPT login recording (`[ap:HAOAN5]` Item 6b):** `plugins/billing-identity.ts` and its daily JSONL folder are deleted (`wire_account_id = NULL` on non-attributed routes).
- **Removed ChatGPT verification turn & legacy switch stores (`[ap:95BZJ7]`):** no verification-turn dispatch on account switch; legacy readiness/wake scripts wait solely for `A3`/`A4` file deletion in `10d`.
- **Removed Claude/meter side machinery:** annual Claude meter and `setup-token` enrollment, `quota_frames`, derived band tables, `oc_subscriptions.attach_pace`, and read-time meter renewals.
