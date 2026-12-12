# Payload proxy routing, retry, Anthropic TTL, and OpenCode plugin config wiring

**Beacon tag:** `opc-proxy-plugins`. Related tags: `opc-opencode-sessions`
([diagram](opc-opencode-sessions.md)), `opc-runtime-code` ([diagram](opc-runtime-code.md)),
`opc-provider-billing` ([diagram](opc-provider-billing.md)),
`opc-usage-store` ([diagram](opc-usage-store.md)), `opc-relay-series`, `opc-addressing`.

**Scope:** current ground truth at `origin/main @6a25bb7b` for `proxy/oc_payload_proxy.py` (:4097),
`proxy/stream_observation.py`, `scripts/oc_pack.py:proxy_cache_ttl`, the 8 OpenCode TypeScript
plugins whose configuration is currently hardcoded or regex/AST-scraped by Python, and those Python
scrapers (`scripts/oc_common.py`, `scripts/claude_headless/context.py`, `scripts/oc_provider_check.py`,
`scripts/oc_prose_probe.py`).

## 1. Payload proxy (`:4097`) routing, retries, TTL, and stream observation today

```mermaid
flowchart LR
    subgraph OC["OpenCode Service (:4096) & Config"]
        OCJ["config/opencode.json<br/>providers.ID.settings.<br/>{baseURL, headerTimeout: 3600000, chunkTimeout: 3600000}<br/>(11 proxied routes; xai has no baseURL -> direct)"]
        IDX["plugins/index.ts (CompanionPluginBundle)<br/>loads exact 12 plugins in lexical order;<br/>registers opencode-companion.source/status RPC"]
    end

    subgraph Proxy["proxy/oc_payload_proxy.py (:4097 · C0-pinned)"]
        FEAT["Optional local proxy/features.json (untracked)<br/>merged onto hardcoded FEATURES/RETRY_DEFAULTS;<br/>invalid JSON/TTL warns stderr & falls back (never aborts :4097)"]
        RTR["route(path) over hardcoded ROUTES (12 prefixes)<br/>anthropic, openrouter, openai, google, xai, moonshotai,<br/>kimi, zai, go, ollama, cmdcode, opendesign<br/>+ DEFAULT_UPSTREAM -> https://api.anthropic.com"]
        XFORM["Request Body Transforms<br/>transform_messages_body (/v1/messages):<br/>reads x-oc-agent against manager_agents/conductor_agents<br/>to rewrite cache_control.ttl (5m default, 1h, off)<br/>transform_responses_body (/v1/responses):<br/>folds configuration_update into reasoning.effort"]
        STRIP["Pre-Forward Header Strip<br/>HOP_BY_HOP + PRIVATE_REQUEST_HEADERS (x-oc-agent)<br/>+ observation_header (x-oc-observe-*)"]
        RETRY["Relay._forward Pre-Byte Retry Loop<br/>RETRY_DEFAULTS: max_retries=10, initial=5s, factor=2,<br/>max_wait=300s, max_retry_after=900s, statuses=[408,429,502,503,504,529]<br/>ROUTE_429_KIND (kimi, zai: 5 retries, 429 peek)<br/>ROUTE_ERROR_KIND (go, ollama, cmdcode, opendesign: 6 retries, 150s budget, >=400 peek)<br/>delegates to allocator_providers.proxy_refusal_kind; stamps x-should-retry: false on stop"]
        HND["HandoffServer · ListenerBroker · receive_listener<br/>(SCM_RIGHTS warm FD transfer; /_proxy/status)"]
    end

    subgraph Obs["proxy/stream_observation.py (Off-Path Observer)"]
        OBS["ObservationStore · RelayWitness · request_metadata<br/>hardcoded OBSERVE_HEADERS (9 x-oc-observe-*), SCHEMA=2,<br/>KINDS={primary,title,generate,compaction},<br/>native_state in {observing,writer_error,subscriber_error,retired}|unavailable,<br/>responses_route (openai /openai/v1/responses), KEEP_HEADERS regex"]
        TAPOUT[("openai-usage-YYYY-MM-DD.jsonl<br/>& /_proxy/status")]
    end

    UP["Upstream Model Providers<br/>(HTTPS · UPSTREAM_KEEPALIVE 60/10/6 · 3600s read timeout)"]
    REQJ[("~/.local/state/opencode-payload-proxy/requests.jsonl<br/>(schema 2 · rotated at 20 MiB)")]

    OCJ --> IDX
    IDX -- "HTTP :4097 + x-oc-agent / x-oc-observe-*" --> RTR
    FEAT --> XFORM & RETRY
    RTR --> XFORM --> STRIP --> RETRY --> UP
    RETRY --> REQJ
    RETRY -.->|"immutable pre-transform body & chunks"| OBS --> TAPOUT
    HND -.-> OBS
```

## 2. The 8 OpenCode TS plugins and Python cross-language scrapers today

```mermaid
flowchart LR
    subgraph Plugins["8 OpenCode TS Plugins (Hardcoded Literals Today)"]
        P1["plugins/anthropic-cache-role.ts<br/>PROXY_AGENT_HEADER = 'x-oc-agent'<br/>stamps event.agent on loopback proxy<br/>(manager_fork gets 1h; manager-quick misses)"]
        P2["plugins/billing-identity.ts<br/>PROVIDERS = [openai, xai, opencode-go, openrouter]<br/>writes billing-identity/YYYY-MM-DD.jsonl"]
        P3["plugins/context-status.ts<br/>inline context-profiles markers<br/>const CONTEXT_PROFILE_DATA = [...]<br/>resolveProfile · ContextStatusPlugin"]
        P4["plugins/openai-usage-tap.ts<br/>inline x-oc-observe-* headers (schema 2)<br/>proxyRoute (/openai/) · nativeAdmission · subscribeNative"]
        P5["plugins/relay-leg-guard.ts<br/>inline LEG_ROWS, AUDIT_ROWS,<br/>serviceRule (/^restart_.*\\.(sh|py|ps1)$/)"]
        P6["plugins/retired-conductor-guard.ts<br/>inline MUTATING_VERBS, PROGRAM_RE<br/>-> oc.sh room holds --index-only --json"]
        P7["plugins/command-memory-cap.ts<br/>inline INSTALL (/usr/local/lib/oc-memory-cap)<br/>and NATIVE_NAMES shell set"]
        P8["plugins/readable-prose.ts<br/>inline export const READABLE_PROSE_RULE,<br/>READABLE_PROSE_REMINDER, GPT_FAMILIES, GPT_MODEL_IDS"]
    end

    subgraph Scrapers["Python Cross-Language Scrapers & Readers Today"]
        PYCOM["scripts/oc_common.py<br/>context_profiles() regex-scrapes context-profiles block<br/>-> context_role · profile_target · oc_seat · claude_headless/context.py"]
        PYCHK["scripts/oc_provider_check.py<br/>_proxy_routes() ast.parse(oc_payload_proxy.py) ROUTES<br/>DIRECT_ON_PURPOSE (xai) + _profiles() regex-scrapes context-status.ts"]
        PYPRS["scripts/oc_prose_probe.py<br/>plugin_text() regex-scrapes export const from readable-prose.ts"]
        PYPCK["scripts/oc_pack.py<br/>proxy_cache_ttl() reads proxy/features.json directly"]
    end

    P3 -.->|"regex scrape"| PYCOM
    P3 -.->|"regex scrape"| PYCHK
    P8 -.->|"export const regex scrape"| PYPRS
    P1 -- "x-oc-agent" --> PRX["proxy/oc_payload_proxy.py"]
    P4 -- "x-oc-observe-*" --> PRX
    PRX -.->|"ast.parse ROUTES"| PYCHK
    FJSON["proxy/features.json (optional)"] -.-> PYPCK & PRX
```

## 3. Live route roster, retry budgets, and refusal modes (`@6a25bb7b`)

| `route_id` | Upstream origin (`ROUTES`) | `opencode.json` `settings.baseURL` | `max_retries` | `retry_budget_s` | Proxy refusal peek | Notes |
|---|---|---|---|---|---|---|
| `anthropic` | `https://api.anthropic.com` | `http://127.0.0.1:4097/v1` | `10` (default) | *(none)* | *(status only)* | Also `DEFAULT_UPSTREAM` for any unprefixed/unmatched path |
| `openrouter` | `https://openrouter.ai` | `http://127.0.0.1:4097/openrouter/api/v1` | `10` | *(none)* | *(status only)* | Cash route |
| `openai` | `https://api.openai.com` | `http://127.0.0.1:4097/openai/v1` | `10` | *(none)* | *(status only)* | `/openai/v1/responses` observed by `stream_observation.py` + effort fold |
| `google` | `https://generativelanguage.googleapis.com` | `http://127.0.0.1:4097/google/v1beta` | `10` | *(none)* | *(status only)* | |
| `xai` | `https://api.x.ai` | *(omitted — direct on purpose)* | `10` | *(none)* | *(status only)* | `oc_provider_check.DIRECT_ON_PURPOSE`; route kept in `ROUTES` |
| `moonshotai` | `https://api.moonshot.ai` | `http://127.0.0.1:4097/moonshotai/v1` | `10` | *(none)* | *(status only)* | Active Kimi K3 route; no `deepseek` route exists |
| `kimi` | `https://api.kimi.ai` | `http://127.0.0.1:4097/kimi/coding/v1` | `5` | *(none)* | `429_only` (`kimi_429_kind`) | Non-transient 429 stops with `x-should-retry: false` |
| `zai` | `https://api.z.ai` | `http://127.0.0.1:4097/zai/api/coding/paas/v4` | `5` | *(none)* | `429_only` (`zai_429_kind`) | Non-transient 429 stops with `x-should-retry: false` |
| `go` | `https://opencode.ai` | `http://127.0.0.1:4097/go/zen/go/v1` | `6` | `150.0` | `all_errors` (`go_refusal_kind`) | Body `retry_hints` read via `allocator_providers.body_retry_after_seconds` |
| `ollama` | `https://ollama.com` | `http://127.0.0.1:4097/ollama/v1` | `6` | `150.0` | `all_errors` (`ollama_refusal_kind`) | Exhausted short budget stamps `x-should-retry: false` |
| `cmdcode` | `https://api.commandcode.ai` | `http://127.0.0.1:4097/cmdcode/provider/v1` | `6` | `150.0` | `all_errors` (`cmdcode_refusal_kind`) | Exhausted short budget stamps `x-should-retry: false` |
| `opendesign` | `https://amr-link.open-design.ai` | `http://127.0.0.1:4097/opendesign/v1` | `6` | `150.0` | `all_errors` (`opendesign_refusal_kind`) | Body ISO reset hint via `allocator_providers.body_retry_after_seconds` |

*(The other 4 of the 12 loaded plugins — `delete-guard.ts`, `mcp-fetch-timeout.ts`, `runon-safeguard.ts`,
and `tool-output-stub.ts` — remain untouched outside this slice; `delete-guard.ts` already reads
`config/delete-guard.json` and is covered by `opc-delete-guard`.)*
