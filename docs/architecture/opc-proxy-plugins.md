# Payload proxy routing, retry, Anthropic TTL, and OpenCode plugin config wiring

**Beacon tag:** `opc-proxy-plugins`. Related tags: `opc-opencode-sessions`
([diagram](opc-opencode-sessions.md)), `opc-runtime-code` ([diagram](opc-runtime-code.md)),
`opc-provider-billing` ([diagram](opc-provider-billing.md)),
`opc-usage-store` ([diagram](opc-usage-store.md)), `opc-relay-series`, `opc-addressing`.

**Scope:** `proxy/oc_payload_proxy.py` (:4097) and `proxy/stream_observation.py` on the landed
`config/transport_routes.json` (`transport-routes/1`) and `config/proxy_wire_contract.json`
(`proxy-wire-contract/1`); the zero-dependency shared loader `plugins/companion-schema.ts` (Bun and Node v24
stdlib, not a 13th plugin); the 8 OpenCode TypeScript plugins that now read single-source JSON configs
instead of hardcoded literals; and the retired Python regex/AST scrapers (`scripts/oc_common.py`,
`scripts/claude_headless/context.py`, `scripts/oc_provider_check.py`, `scripts/oc_prose_probe.py`).
`scripts/oc_pack.py:proxy_cache_ttl` reads the same wire contract.

## 1. Payload proxy, stream observation, and the JSON-backed plugins

```mermaid
flowchart LR
    subgraph CFG["Single-Source C0-Pinned JSON Configs (Zero Twins, Zero TOML in TS)"]
        OCJ["config/opencode.json<br/>sole owner of providers.ID.settings.<br/>{baseURL, headerTimeout, chunkTimeout}"]
        TRJ["config/transport_routes.json (transport-routes/1)<br/>12 live routes incl. moonshotai, unprefixed Anthropic fallback,<br/>xai direct_on_purpose, exact live RETRY_DEFAULTS"]
        PWJ["config/proxy_wire_contract.json (proxy-wire-contract/1)<br/>x-oc-lifetime-class, legacy strip x-oc-agent, x-oc-observe-*,<br/>TTL overrides {manager:1h, conductor:1h}, observe schema 2"]
        PLJ["Plugin JSON Configs:<br/>session_metadata.schema.json · context_profiles.json<br/>lifecycle_commands.json · command_memory_cap.json<br/>prompt_rules.json · stamp_rows.json (H04) · allocator-providers.json"]
        FEAT["Optional local proxy/features.json (untracked)<br/>C19 safe: corrupt/unknown/retired keys warn stderr & fall back;<br/>never aborts :4097 startup"]
    end

    subgraph Loaders["Zero-Dep C0 Loaders & OpenCode Plugin Bundle"]
        TSS["plugins/companion-schema.ts (Bun + Node v24 stdlib · fail-closed)<br/>(not a 13th plugin; plugins/index.ts stays exact 12 IDs)"]
        PYT["scripts/transport_routes.py (@lru_cache · fail-closed)"]
        PLG["8 OpenCode TS Plugins (JSON-backed via companion-schema.ts):<br/>anthropic-cache-role (x-oc-lifetime-class; never caches 'base')<br/>billing-identity (billedProviders()) · context-status<br/>openai-usage-tap · relay-leg-guard · retired-conductor-guard<br/>command-memory-cap · readable-prose (rule/reminder in prompt_rules.json; GPT match moves in AP-P4)"]
        PYRD["Python Readers (Zero Regex/AST Scrapers):<br/>oc_common.context_profiles · claude_headless/context<br/>oc_provider_check (parity check) · oc_prose_probe · oc_pack"]
    end

    subgraph Proxy["proxy/oc_payload_proxy.py (:4097) & stream_observation.py"]
        RTR["route(path) via transport_routes.route_for_path<br/>12 routes + unprefixed Anthropic fallback"]
        XFORM["transform_messages_body (x-oc-lifetime-class -> 5m|1h|off)<br/>transform_responses_body (effort fold)"]
        STRIP["Pre-Forward Strip: HOP_BY_HOP + x-oc-lifetime-class<br/>+ legacy x-oc-agent + x-oc-observe-*"]
        RETRY["Relay._forward Pre-Byte Retry Loop<br/>live RETRY_DEFAULTS + proxy_refusal_mode (429_only/all_errors)<br/>delegates to allocator_providers.proxy_refusal_kind"]
        OBS["stream_observation.py (wire contract from proxy_wire_contract.json)<br/>-> openai-usage-YYYY-MM-DD.jsonl & /_proxy/status (+schema_versions)"]
    end

    TRJ --> PYT & TSS
    PWJ --> Proxy & TSS & PYRD
    PLJ --> TSS & PYRD
    OCJ --> PYT
    FEAT -.-> Proxy & PYRD
    TSS --> PLG
    PYT --> Proxy & PYRD
    PLG -- "x-oc-lifetime-class & x-oc-observe-*" --> RTR --> XFORM --> STRIP --> RETRY
    RETRY -.-> OBS
```

## 2. Live route roster, retry budgets, and refusal modes (config/transport_routes.json)

| `route_id` | Upstream origin (`routes[].upstream_base`) | `opencode.json` `settings.baseURL` | `max_retries` | `retry_budget_s` | `proxy_refusal_mode` | Notes |
|---|---|---|---|---|---|---|
| `anthropic` | `https://api.anthropic.com` | `http://127.0.0.1:4097/v1` | `10` (default) | *(none)* | *(null — status only)* | Also `default_upstream` for any path whose first segment is not one of the twelve routes |
| `openrouter` | `https://openrouter.ai` | `http://127.0.0.1:4097/openrouter/api/v1` | `10` | *(none)* | *(null — status only)* | Cash route |
| `openai` | `https://api.openai.com` | `http://127.0.0.1:4097/openai/v1` | `10` | *(none)* | *(null — status only)* | `/openai/v1/responses` observed by `stream_observation.py` + effort fold |
| `google` | `https://generativelanguage.googleapis.com` | `http://127.0.0.1:4097/google/v1beta` | `10` | *(none)* | *(null — status only)* | |
| `xai` | `https://api.x.ai` | *(omitted — direct on purpose)* | `10` | *(none)* | *(null — status only)* | `direct_on_purpose: true` with reason `"direct on purpose: a used-up Grok pool must reach the Sol fallback at once"`; route kept in `routes` |
| `moonshotai` | `https://api.moonshot.ai` | `http://127.0.0.1:4097/moonshotai/v1` | `10` | *(none)* | *(null — status only)* | Active Kimi K3 route; no `deepseek` route exists |
| `kimi` | `https://api.kimi.ai` | `http://127.0.0.1:4097/kimi/coding/v1` | `5` | *(none)* | `429_only` | Non-transient 429 stops with `x-should-retry: false` |
| `zai` | `https://api.z.ai` | `http://127.0.0.1:4097/zai/api/coding/paas/v4` | `5` | *(none)* | `429_only` | Non-transient 429 stops with `x-should-retry: false` |
| `go` | `https://opencode.ai` | `http://127.0.0.1:4097/go/zen/go/v1` | `6` | `150.0` | `all_errors` | Body `retry_hints` read via `allocator_providers.body_retry_after_seconds` |
| `ollama` | `https://ollama.com` | `http://127.0.0.1:4097/ollama/v1` | `6` | `150.0` | `all_errors` | Exhausted short budget stamps `x-should-retry: false` |
| `cmdcode` | `https://api.commandcode.ai` | `http://127.0.0.1:4097/cmdcode/provider/v1` | `6` | `150.0` | `all_errors` | Exhausted short budget stamps `x-should-retry: false` |
| `opendesign` | `https://amr-link.open-design.ai` | `http://127.0.0.1:4097/opendesign/v1` | `6` | `150.0` | `all_errors` | Body ISO reset hint via `allocator_providers.body_retry_after_seconds` |

`allocator_providers.proxy_refusal_kind` is the one refusal classifier the retry loop delegates to; the
`proxy_refusal_mode` column says which errors of a route may still be refused after retries (`429_only`)
and which are always classified (`all_errors`). The exact live `RETRY_DEFAULTS` (`enabled: true`,
`max_retries: 10`, `initial_s: 5.0`, `factor: 2.0`, `max_wait_s: 300.0`, `max_retry_after_s: 900.0`,
`statuses: [408, 429, 502, 503, 504, 529]`) and the per-route `max_retries`/`retry_budget_s` above are the
only retry policy; `transport_routes.retry_defaults_dict()` synthesizes the live object with zero in-file
duplication.

*(The other 4 of the 12 loaded plugins — `delete-guard.ts`, `mcp-fetch-timeout.ts`, `runon-safeguard.ts`,
and `tool-output-stub.ts` — remain untouched outside this slice; `delete-guard.ts` already reads
`config/delete-guard.json` and is covered by `opc-delete-guard`. `plugins/companion-schema.ts` is a loader,
not a 13th plugin: `plugins/index.ts` stays the exact 12 IDs. `plugins/readable-prose.ts` keeps inline
`GPT_FAMILIES`/`GPT_MODEL_IDS` intact until Tail Packet 2 `AP-P4` retargets it to
`config/models.json:gpt_readable_prose`.)*
