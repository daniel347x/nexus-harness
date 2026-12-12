# Provider policy, subscription adapters, and billing seams

**Beacon tag:** `opc-provider-billing`. Related tags: `opc-allocator` ([diagram](opc-allocator.md)),
`opc-usage-store` ([diagram](opc-usage-store.md)), `opc-proxy-plugins` ([diagram](opc-proxy-plugins.md)),
`opc-neon-usage` ([diagram](opc-neon-usage.md)), `opc-stores` ([diagram](opc-stores.md)),
`opc-runtime-code` ([diagram](opc-runtime-code.md)).

**Scope:** current ground truth at `origin/main @6a25bb7b` for provider policy data
(`config/allocator-providers.json`, `allocator-providers/1`), the subscription account registry and
external usage adapters (`oc_subscriptions.py`, `oc_usage_api.py`, `oc_usage_*.py`), running-session
pool attribution (`oc_running_accounts.py`), provider setup verification (`oc_provider_check.py`),
and the scattered hardcoded provider/family/pool tables read by posture, seat selection, usage
reports, and the Manager App's Tokens layer.

## 1. Provider policy, subscription adapters, and scattered consumer tables today

```mermaid
flowchart LR
    subgraph Policy["Provider Policy Data (C0 @lru_cache)"]
        APJ["config/allocator-providers.json<br/>(allocator-providers/1 · 13 _REQUIRED keys:<br/>schema, seat_caps, rules.no_chinese,<br/>12-row model-maker families list, family_display,<br/>model_variants, model_twins, claude_subscription,<br/>peak_clocks, go_peak_models, defaults,<br/>conversions, refusals + refusals.route_providers)"]
        APY["scripts/allocator_providers.py<br/>load_provider_data (@lru_cache) · route_providers<br/>extract_provider_code · proxy_refusal_kind<br/>classify_refusal · is_refusal_error · error_code_of<br/>model_family · normalize_window_identity<br/>is_model_scoped_window · claude_subscription_tier"]
    end

    subgraph Registry["Private Account Registry & Subscription Adapters"]
        SUBJSON["~/.config/opencode-companion/subscriptions.json<br/>(editor schema: config/subscriptions.schema.json;<br/>never read at runtime)"]
        SUBPY["scripts/oc_subscriptions.py<br/>hardcoded PROVIDERS (12), SOURCE,<br/>ALLOWED_PROVIDER_DATA, _static_capabilities,<br/>ADAPTERS · load · accounts · status<br/>billing_account · conform · read_usage<br/>read_all · snapshot · switch_account · main"]
        API["scripts/oc_usage_api.py<br/>active_api_key · read_provider<br/>(OpenCode credential lookup + identity cache/backoff)"]
        ADAP["External HTTP & Ledger Adapters<br/>oc_usage_{kimi,zai,grok,openrouter,ollama,<br/>opendesign,go,cmdcode,ledger}.py"]
        NAT["Native Account Readers (sibling slices)<br/>oc_claude_usage · chatgpt_accounts · oc_usage_neon"]
    end

    subgraph Billing["Running Pools, Credential Tap & Hardcoded Consumers Today"]
        RUNACC["scripts/oc_running_accounts.py<br/>hardcoded PROVIDER_POOLS (5 providers only;<br/>misses ollama-cloud, commandcode, opendesign)<br/>session_pool · usage_facts · build_running_json"]
        BILLPLUG["plugins/billing-identity.ts<br/>hardcoded PROVIDERS (openai, xai, opencode-go, openrouter)<br/>-> billing-identity/YYYY-MM-DD.jsonl"]
        POS["scripts/oc_posture.py<br/>hardcoded METER_FAMILIES, CALL_FAMILIES,<br/>PRIMARY_WINDOW, PEAK_FAMILIES<br/>(imported by room.py:697, pane_tokens, oc_view_usage)"]
        SEATP["scripts/oc_seat_posture.py<br/>hardcoded DEEPSEEK_POOLS (:55), FAMILY_WORDS (:56)<br/>(imported by oc_seat, oc_relay, oc_view_research:197,<br/>switchboard/admission.py:68)"]
        VIEWU["scripts/oc_view_usage.py<br/>hardcoded FAMILY_NAMES · run_usage"]
        USGREP["scripts/usage_db_report.py & allocator_status.py<br/>hardcoded ACCOUNT_PROVIDERS (6 meters only),<br/>RATE_METERS, inline provider dicts (:141,:396,:740)"]
        USGDB["usage_db_sources (BILLED_PROVIDERS)<br/>usage_db_refusals (SINGLE_ACCOUNT: 3 plans)<br/>oc_usage_db:112 (inline SQL IN zai/kimi)"]
        PANE["transcription-pane/pane_tokens.py<br/>hardcoded FAMILY_ORDER, ACCOUNT_ORDER, BURN_NAMES"]
        PCHK["scripts/oc_provider_check.py<br/>DIRECT_ON_PURPOSE + AST-scrapes proxy ROUTES<br/>+ regex-scrapes context-status.ts profiles"]
    end

    APJ --> APY
    SUBJSON --> SUBPY
    APY --> SUBPY & USGREP & USGDB
    SUBPY --> API --> ADAP
    SUBPY --> NAT
    SUBPY --> RUNACC & POS & PCHK
    BILLPLUG -.->|"joined by billing_account"| SUBPY
    BILLPLUG -.->|"day files"| USGDB
    POS --> SEATP & VIEWU & PANE
    USGREP -->|"ACCOUNT_PROVIDERS"| POS
```

## 2. Subscription providers and account semantics today

| `meter_id` (`oc_subscriptions.PROVIDERS`) | OpenCode `call_provider` | Family (`oc_posture`) | Credential / billing seam today | Notes & gaps today |
|---|---|---|---|---|
| `claude` | `anthropic` | `claude` | Enrolled Claude Code login (`oc_claude_usage`) | Multi-login (`keep_login`); switch modes `new_work`, `migrate` |
| `chatgpt` | `openai` | `chatgpt` | Enrolled Codex login (`chatgpt_accounts`) + `billing-identity.ts` | Multi-login (`follow_active`); switch mode `activate` |
| `grok` | `xai` | `grok` | OpenCode OAuth/key (`oc_usage_grok`) + `billing-identity.ts` | Direct-on-purpose (`xai` has no proxy `baseURL` in `opencode.json`) |
| `kimi` | `kimi-code-plan-global` | `kimi` | OpenCode key (`oc_usage_kimi`) | Single account (`main`); `oc_usage_db:112` hardcodes SQL backfill |
| `zai` | `zai-coding-plan` | `glm` | OpenCode key (`oc_usage_zai`) | Single account (`main`); peak clock in `allocator-providers.json` |
| `opencode-go` | `opencode-go` | `go` | OpenCode key (`oc_usage_go`) + `billing-identity.ts` | Missing from `ACCOUNT_PROVIDERS` (`--account opencode-go:go` fails prefix split); `billing_account` holds `'go'` or `'cred_...'` |
| `ollama` | `ollama-cloud` | `ollama` | OpenCode key (`oc_usage_ollama`) | Missing from `PROVIDER_POOLS`, `ACCOUNT_PROVIDERS`, `SINGLE_ACCOUNT`, `oc_usage_db:112` |
| `commandcode` | `commandcode` | `cmdcode` | OpenCode key (`oc_usage_cmdcode`) | Missing from `PROVIDER_POOLS`, `ACCOUNT_PROVIDERS`, `SINGLE_ACCOUNT`, `oc_usage_db:112` |
| `opendesign` | `opendesign` | `opendesign` | Vela control login (`oc_usage_opendesign`) | Missing from `PROVIDER_POOLS`, `ACCOUNT_PROVIDERS`, `SINGLE_ACCOUNT`, `oc_usage_db:112` |
| `openrouter` | `openrouter` | `openrouter` | OpenCode Bearer key (`oc_usage_openrouter`) + `billing-identity.ts` | Balance-only (`balance:*`); cash route |
| `neon` | `antigravity` | `neon` | Local native `agy` quota + pooled host estimate (`oc_usage_neon`) | Covered in [opc-neon-usage.md](opc-neon-usage.md); manual sign-in |
| `ledger` | *(derived)* | *(derived)* | Read-only estimate from `usage.sqlite` (`oc_usage_ledger`) | Covers `settings.providers` when no native endpoint answers |

## 3. Deliberate policies and their live owners (preserved unchanged)

| Policy | Live owner on `@6a25bb7b` | What it does |
|---|---|---|
| Neon standing/background exclusion | `scripts/background_seat_policy.py` | Refuses Neon on standing/background ladders and helpers of background parents independently of posture |
| Company-facing Chinese-model exclusion | `config/allocator-providers.json` (`rules.no_chinese`) + `scripts/oc_view_research.py:company_facing` | Filters Chinese maker families for company-facing programs (`sensitivity_class` belongs to `W6-Engine-Typed`) |
| Cash-route admission | `scripts/oc_allocator_compile.py:302-345,590-591,638-646` | Read from seat ladders (`alloc_ladders`), never stored in `allocator-providers.json` |
| Pricing vs launch eligibility separation | `scripts/usage_db_prices.py` (`LIST_PRICES`, `GLM`, `GPT62_PRICES`) + `scripts/oc_allocator_price.py` | List and calibrated prices stay separate from `oc_seat_posture.step_down` launch eligibility |
| Model-maker vs subscription families | `config/allocator-providers.json` (`families` 12-row list + `family_display`) | `families` maps model IDs to 12 maker families (`allocator_providers.py:85-87` fails closed if not a list of `{family, keys}`); subscription pools are a separate axis |
