# Provider policy, subscription adapters, and billing seams

**Beacon tag:** `opc-provider-billing`. Related tags: `opc-claude-seats` ([diagram](opc-claude-seats.md)),
`opc-allocator` ([diagram](opc-allocator.md)),
`opc-usage-store` ([diagram](opc-usage-store.md)), `opc-proxy-plugins` ([diagram](opc-proxy-plugins.md)),
`opc-neon-usage` ([diagram](opc-neon-usage.md)), `opc-stores` ([diagram](opc-stores.md)),
`opc-runtime-code` ([diagram](opc-runtime-code.md)).

**Scope:** single-source provider policy in `config/allocator-providers.json` (`allocator-providers/2`: every
v1 `_REQUIRED` key intact, plus `subscription_families`, the 12-row `providers` table and
`account_display_order`), the transport contract in `config/transport_routes.json`
(`transport-routes/1`), the subscription account registry and external usage adapters
(`oc_subscriptions.py`, `oc_usage_api.py`, `oc_usage_*.py`), running-session pool attribution
(`oc_running_accounts.py`), provider setup verification (`oc_provider_check.py`), and every posture,
seat-selection, report and Manager App consumer that now reads the registries through
`allocator_providers.py` and `transport_routes.py` instead of a hardcoded provider/family/pool table.

## 1. Provider policy, subscription adapters, and unified consumers

```mermaid
flowchart LR
    subgraph Policy["Single-Source Provider & Transport Policy (C0 @lru_cache)"]
        APJ["config/allocator-providers.json<br/>(allocator-providers/2 · all 13 _REQUIRED v1 keys intact:<br/>12-row model-maker families list, family_display, rules.no_chinese;<br/>+ additive subscription_families, 12-row providers, account_display_order;<br/>refusals.route_providers retired onto transport_routes.json)"]
        TRJ["config/transport_routes.json<br/>(transport-routes/1 · 12 live routes incl. moonshotai,<br/>unprefixed Anthropic fallback, xai direct_on_purpose, live RETRY_DEFAULTS)"]
        APY["scripts/allocator_providers.py (@lru_cache)<br/>load_provider_data · subscription_providers · provider_spec<br/>billed_providers · single_account_map · meter_families · call_families<br/>primary_windows · peak_families · deepseek_pools · family_aliases<br/>normalize_billing_account · parse_account_filter · descriptor_dict (H20)<br/>route_providers (delegates to transport_routes)"]
        TRY["scripts/transport_routes.py (@lru_cache)<br/>load_routes · route_for_path · route_providers · check_opencode_config_parity"]
    end

    subgraph Registry["Private Account Registry & Thin Subscription Adapters"]
        SUBJSON["~/.config/opencode-companion/subscriptions.json<br/>(IDE schema: config/subscriptions.schema.json; parity-tested)"]
        SUBPY["scripts/oc_subscriptions.py<br/>ADAPTERS (executable hooks only; set == subscription_providers)<br/>load · accounts · status · billing_account · conform<br/>read_usage · read_all · snapshot · switch_account · main"]
        API["scripts/oc_usage_api.py<br/>active_api_key · read_provider"]
        ADAP["External HTTP & Ledger Adapters<br/>oc_usage_{kimi,zai,grok,openrouter,ollama,<br/>opendesign,go,cmdcode,ledger}.py"]
        NAT["Native Account Readers (untouched siblings)<br/>oc_usage (Claude OAuth/frames · see opc-claude-seats.md) · chatgpt_accounts · oc_usage_neon"]
    end

    subgraph Billing["Unified Consumers (Zero Hardcoded Provider/Family Tables)"]
        RUNACC["scripts/oc_running_accounts.py<br/>(PROVIDER_POOLS and usage_facts deleted)<br/>session_pool · build_running_json over active Room rows only<br/>public account · typed provider/model/agent · created/recency"]
        ROOM["Room.sessions(running=True) · fully cursor-paged<br/>oc_running.collect_running (zero native inventory or usage SQL)<br/>exact Room parent IDs for ownership; missing facts stay null"]
        GLOBAL["Only three global account/config reads:<br/>plan_labels · claude_default_label · chatgpt_active_label"]
        BILLPLUG["plugins/billing-identity.ts via companion-schema.ts<br/>(billedProviders() from allocator-providers/2)<br/>-> billing-identity/YYYY-MM-DD.jsonl"]
        POS["scripts/oc_posture.py & oc_seat_posture.py<br/>(METER_FAMILIES, CALL_FAMILIES, PRIMARY_WINDOW, PEAK_FAMILIES,<br/>DEEPSEEK_POOLS, FAMILY_WORDS deleted)"]
        VIEWU["scripts/oc_view_usage.py & allocator_status.py<br/>(FAMILY_NAMES deleted; parse_account_filter)"]
        USGREP["scripts/usage_db_report.py & usage_db_{sources,refusals}<br/>(ACCOUNT_PROVIDERS, RATE_METERS, BILLED_PROVIDERS,<br/>SINGLE_ACCOUNT, oc_usage_db:112 SQL deleted)"]
        PANE["transcription-pane/pane_tokens.py<br/>(FAMILY_ORDER, ACCOUNT_ORDER, BURN_NAMES deleted;<br/>descriptor_dict ready for H20 GET /api/app/metadata)"]
        PCHK["scripts/oc_provider_check.py<br/>(AST/regex scrapers & DIRECT_ON_PURPOSE deleted;<br/>uses transport_routes + context_profiles.json)"]
    end

    APJ --> APY & BILLPLUG
    TRJ --> TRY --> APY
    SUBJSON --> SUBPY
    APY --> SUBPY & RUNACC & POS & VIEWU & USGREP & PANE
    TRY --> PCHK & USGREP
    SUBPY --> API --> ADAP
    SUBPY --> NAT
    SUBPY --> GLOBAL & POS & PCHK
    GLOBAL --> RUNACC
    ROOM --> RUNACC
    BILLPLUG -.->|"joined by billing_account"| SUBPY
    BILLPLUG -.->|"day files"| USGREP
```

Running-session identity and custody come only from `Room`: Claude and Neon keep the session's projected account,
never the default for new work. OpenCode ChatGPT retains its declared follow-active semantics. Missing model,
provider or agent stays null; OpenCode context tokens and unavailable call timestamps are not filled from
`usage.sqlite`. The proxy status footer is separate operational telemetry, not another session inventory.

## 2. Subscription providers and account semantics

| `meter_id` (`allocator-providers/2` `providers.<meter_id>`) | OpenCode `call_provider` | Family (`subscription_families`) | Credential / billing seam | Notes |
|---|---|---|---|---|
| `claude` | `anthropic` | `claude` | Enrolled Claude Code login (`oc_usage.account_usage` / `_shared_claude_usage` / `_read_claude_usage`; see [opc-claude-seats.md](opc-claude-seats.md)) | Multi-login (`keep_login`); switch modes `new_work`, `migrate`; no billing identity (`oc_claude_usage.py` is the separate raw JSONL token-usage reporter) |
| `chatgpt` | `openai` | `chatgpt` | Enrolled Codex login (`chatgpt_accounts`) + `billing-identity.ts` | Multi-login (`follow_active`); switch mode `activate`; billed through `billed_providers()` |
| `grok` | `xai` | `grok` | OpenCode OAuth/key (`oc_usage_grok`) + `billing-identity.ts` | Direct-on-purpose (`xai` has no proxy `baseURL` in `config/opencode.json`; `direct_on_purpose: true` in `transport_routes.json`) |
| `kimi` | `kimi-code-plan-global` | `kimi` | OpenCode key (`oc_usage_kimi`) | Single account (`main`) via `single_account_map()`; `parse_account_filter` resolves both `kimi` and `kimi-code-plan-global` |
| `zai` | `zai-coding-plan` | `glm` | OpenCode key (`oc_usage_zai`) | Single account (`main`) via `single_account_map()`; peak clock in `allocator-providers.json` |
| `opencode-go` | `opencode-go` | `go` | OpenCode key (`oc_usage_go`) + `billing-identity.ts` | Billing identity: `billing_account` holds `'go'` or `'cred_...'`, never overwritten; `refusal_default_account: "main"` feeds `single_account_map(include_refusal_defaults=True)`; `parse_account_filter` resolves `opencode-go:go` and `opencode-go:main` |
| `ollama` | `ollama-cloud` | `ollama` | OpenCode key (`oc_usage_ollama`) | Single account (`main`); covered by `single_account_map()` and by `oc_running_accounts` (all 11 non-ledger plans) |
| `commandcode` | `commandcode` | `cmdcode` | OpenCode key (`oc_usage_cmdcode`) | Single account (`main`); covered by `single_account_map()` and by `oc_running_accounts` (all 11 non-ledger plans) |
| `opendesign` | `opendesign` | `opendesign` | Vela control login (`oc_usage_opendesign`) | Single account (`main`); covered by `single_account_map()` and by `oc_running_accounts` (all 11 non-ledger plans) |
| `openrouter` | `openrouter` | `openrouter` | OpenCode Bearer key (`oc_usage_openrouter`) + `billing-identity.ts` | Credential key; balance-only (`rate_meter` null); cash route |
| `neon` | `antigravity` | `neon` | Local native `agy` quota + pooled host estimate (`oc_usage_neon`) | Covered in [opc-neon-usage.md](opc-neon-usage.md); multi-login; manual sign-in; no transport route |
| `ledger` | *(derived)* | *(derived)* | Read-only estimate from `usage.sqlite` (`oc_usage_ledger`) | `ledger_estimate`: covers `settings.providers` when no native endpoint answers |

## 3. Deliberate policies and their live owners (preserved unchanged)

| Policy | Live owner | What it does |
|---|---|---|
| Neon standing/background exclusion | `scripts/background_seat_policy.py` | Refuses Neon on standing/background ladders and helpers of background parents independently of posture |
| Company-facing Chinese-model exclusion | `config/allocator-providers.json` (`rules.no_chinese`) + `scripts/oc_view_research.py:company_facing` | Filters Chinese maker families for company-facing programs (`sensitivity_class` belongs to `W6-Engine-Typed`) |
| Cash-route admission | `scripts/oc_allocator_compile.py:302-345,590-591,638-646` | Read from seat ladders (`alloc_ladders`), never stored in `allocator-providers.json` |
| Pricing vs launch eligibility separation | `scripts/usage_db_prices.py` (`LIST_PRICES`, `GLM`, `GPT62_PRICES`) + `scripts/oc_allocator_price.py` | List and calibrated prices stay separate from `oc_seat_posture.step_down` launch eligibility |
| Model-maker vs subscription families | `config/allocator-providers.json` (`families` 12-row list + `family_display`) | `families` maps model IDs to 12 maker families (`allocator_providers.py:85-87` fails closed if not a list of `{family, keys}`); subscription pools are a separate axis |
