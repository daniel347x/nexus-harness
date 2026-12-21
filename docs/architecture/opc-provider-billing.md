# Provider policy, provider-owned meter reads (`A3`/`A4`), `proxy_exchanges` (`R11`), OpenRouter preflight, and exact-id pricing

**Beacon tag:** `opc-provider-billing`.
**Related diagrams:** [Claude seats](opc-claude-seats.md) (`opc-claude-seats`), [seat allocator](opc-allocator.md) (`opc-allocator`), [DeepSeek pool choice](opc-pool-choice.md) (`opc-pool-choice`), [usage store](opc-usage-store.md) (`opc-usage-store`), [Neon usage](opc-neon-usage.md) (`opc-neon-usage`), [proxy and plugins](opc-proxy-plugins.md) (`opc-proxy-plugins`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/oc_usage.py`, `scripts/oc_usage_api.py`, `scripts/oc_usage_{go,ollama,cmdcode,opendesign,zai,kimi,grok,openrouter,neon,ledger}.py`, `scripts/oc_chatgpt_accounts.py`, `scripts/chatgpt_accounts.py`, `scripts/oc_subscriptions.py`, `scripts/oc_provider_check.py`, `scripts/oc_running_accounts.py`, `scripts/engine/proxy/{schema,store}.py` H3, `proxy/oc_payload_proxy.py`, `scripts/engine/alloc/fillers.py` A5, `scripts/allocator_providers.py`, `config/allocator-providers.json`; `A3`/`A4`, `A6`, `O4`, `K1`, `[ap:95BZJ7]`, and `[ap:HAOAN5]` applied).

Subscription meters follow their provider-owned readers. The `oc_usage_api.py` adapter seam is stateless; F1 Claude in `oc_usage.py` uses `claude_headless.accounts.read_bound_usage_and_profile` and its shared locked 60 s memo per exact token, including failures. Injected fetches bypass the memo; native auth is checked separately. Meter reads do not renew credentials, and no per-call OpenCode login-note plugin remains (`[ap:HAOAN5]`). Account registries and switches (`A4`) run through directory-locked `oc_subscriptions.enroll` (R16), 3-step `oc_chatgpt_accounts.use_account` (R18, zero verification turn), and loud `oc_provider_check` (`--live`, `agent_catalog` only). Wire-level billing attribution lives in the payload proxy's `proxy_exchanges` table in `engine.sqlite3` (`Store.write("proxy")`, H3), with `wire_account_id = NULL` on non-attributed routes.

## 1. Direct provider adapters and shared Claude reads (`A3`), account registries (`A4`), `proxy_exchanges` (`R11`), OpenRouter gate, and exact-id pricing

```mermaid
flowchart TB
    subgraph CONFIG["Static Provider, Pricing & Account Registry Authority (A4)"]
        PROV["config/allocator-providers.json + scripts/allocator_providers.py<br/>exact model_entry · call_families · background_work · pool_start_gate ·<br/>route_providers · extract_structured_refusal_code"]
        PRICE["allocator_providers.resolve_catalog_cost(model_id) + oc_provider_check.py<br/>direct catalog fetch · exact-id pricing lookup ONLY · agent_catalog only · loud --live<br/>(zero -fast stripping or dated-family proxies)"]
        ENROLL["oc_subscriptions.py (snapshot | use | enroll · R16 directory-locked enroll)<br/>fixed ~/.config/opencode-companion/subscriptions.json<br/>oc_chatgpt_accounts.py (use | list | status · R18 3-step switch; zero verification turn)"]
    end

    subgraph METERS["Provider-Owned Meter Readers · direct adapters and F1 Claude (A3)"]
        CL_M["Claude (oc_usage.py F1): separate native auth check -> bound profile + usage<br/>shared locked 60 s disk memo per exact token (including failures; injected fetches bypass)<br/>(account.uuid / organization.uuid scope check · zero annual meter · zero quota_frames)"]
        CG_M["ChatGPT Codex (oc_usage.py direct): direct endpoint read per mapped account"]
        DS_M["DeepSeek 4 pools + Z.ai + Kimi (R17 pool_start_gate)<br/>oc_usage_{go,ollama,cmdcode,opendesign,zai,kimi}.py<br/>fail-closed direct fetch via oc_usage_api.register_provider / read_provider"]
        GK_M["Grok subscription meter (oc_usage_grok.py)<br/>direct read + R19 explicit oc.sh usage --provider grok --renew token refresh"]
        AG_M["Antigravity (Neon): oc_usage_neon.py -> stateless host / agy usage --json<br/>live meter read at act (opc-neon-usage.md)"]
        OR_M["OpenRouter cash: declared OpenRouter pool identity<br/>oc_usage_openrouter.py; choose_seat preserves pool='openrouter'<br/>F3 X1 downstream preflight: read_openrouter_preflight + evaluate_openrouter_admission<br/>(5-step Desk D-368 check vs openrouter_min_remaining_usd; program exclusions / pool closures apply separately)"]
    end

    subgraph PROXY_R11["Payload Proxy Ledger · H3 (engine/proxy/{schema,store}.py)"]
        PX["oc-payload-proxy.service (proxy/oc_payload_proxy.py, :4097)<br/>strips inbound credential headers · unique e-<uuid4> exchange_id<br/>plain INSERT 'forwarded' -> CAS 'completed' | 'failed'"]
        R11[("engine.sqlite3 · proxy module (v1)<br/>proxy_exchanges (13 cols · 3 proxy_* indexes)<br/>wire_account_kind: chatgpt_account_id | opencode_credential_id | NULL<br/>stream_outcome: normal_end | read_error | write_error | unknown<br/>pruned by job:oc-engine-retention via proxy_exchange_retention_days")]
    end

    subgraph DISP["Read-Only Displays, Running Accounts (A6) & Usage Ledger"]
        OUT["Room.proxy_exchanges · Room.proxy_exchanges_by_account<br/>oc.sh posture · oc.sh usage · oc_usage_ledger.py (read-only usage.sqlite spend)<br/>oc_running.collect_running -> Room.running_sessions; supplied rows -> oc_running_accounts.pool_map (A6) ·<br/>usage_db_login.py & usage_db_refusals.py -> usage.sqlite (opc-usage-store.md)"]
    end

    PROV --> METERS
    PROV --> PRICE
    ENROLL --> METERS
    PX -->|"Store.write('proxy')"| R11
    R11 --> OUT
    METERS --> OUT
    PRICE --> OUT
```

## 2. Retired billing and readiness mechanisms (`[ap:95BZJ7]`, `[ap:HAOAN5]`, `A3`/`A4`)

- **Deleted modules (`A3`/`A4`):** `scripts/oc_usage_wake.py`, `scripts/oc_neon_statusline.py`, `scripts/chatgpt_readiness.py`, and `plugins/billing-identity.ts` (and its daily JSONL folder; `wire_account_id = NULL` on non-attributed routes, `[ap:HAOAN5]` Item 6b).
- **Removed ChatGPT verification turn & legacy switch stores (`[ap:95BZJ7]`, `A4`):** `oc_chatgpt_accounts.py` performs the 3-step R18 switch with zero verification-turn dispatch and zero readiness side store.
- **Removed Claude/meter side machinery:** annual Claude meter and `setup-token` enrollment, `quota_frames`, derived band tables, `oc_subscriptions.attach_pace`, and read-time meter renewals (only explicit `--provider grok --renew` exists, `R19`).
