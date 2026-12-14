# Provider policy, subscription adapters, account switching, renewal, and billing seams

**Beacon tag:** `opc-provider-billing`. Related tags: `opc-claude-seats` (`docs/architecture/opc-claude-seats.md` on `origin/d2/curation-claude-seats`),
`opc-allocator` ([diagram](opc-allocator.md)),
`opc-usage-store` ([diagram](opc-usage-store.md)), `opc-proxy-plugins` ([diagram](opc-proxy-plugins.md)),
`opc-neon-usage` ([diagram](opc-neon-usage.md)), `opc-stores` ([diagram](opc-stores.md)),
`opc-runtime-code` ([diagram](opc-runtime-code.md)), `opc-manager` ([diagram](opc-manager.md)).

**Scope (current state at commit `28dab6a91`):**
1. Single-source provider policy (`config/allocator-providers.json` v2) and transport contract (`config/transport_routes.json` v1), the private account registry (`subscriptions.json`), external/native usage adapters (`oc_subscriptions.py`, `oc_usage.py`, `oc_usage_api.py`, `oc_usage_*.py`), running-session pool attribution (`oc_running_accounts.py`), and unified consumers.
2. **Account switching, activation, and OAuth renewal seams:** CLI `oc_subscriptions.switch_account` (`_switch_claude`, `_switch_chatgpt`, `declare_neon`), `oc_claude_accounts.use`/`status`, `claude_headless/accounts.py`, Manager App `AccountSwitch` / `LoginRenewals` / `ChatGptSwitch`, `oc_usage.trigger_claude_renewal`, `oc_usage_wake`, `oc_usage_grok`, and Codex OAuth rotation.

---

## 1. Provider policy, subscription adapters, and unified consumers

```mermaid
flowchart LR
    subgraph Policy["Single-Source Provider &amp; Transport Policy (@lru_cache)"]
        APJ["config/allocator-providers.json (allocator-providers/2)<br/>12 model-maker families, family_display, rules.no_chinese,<br/>subscription_families, 12-row providers, account_display_order"]
        TRJ["config/transport_routes.json (transport-routes/1)<br/>12 live routes incl. moonshotai, unprefixed Anthropic, xai direct_on_purpose"]
        APY["scripts/allocator_providers.py (@lru_cache)<br/>load_provider_data · subscription_providers · billed_providers<br/>single_account_map · meter/call_families · deepseek_pools<br/>normalize_billing_account · parse_account_filter · descriptor_dict"]
        TRY["scripts/transport_routes.py (@lru_cache)<br/>load_routes · route_for_path · route_providers · check_opencode_config_parity"]
    end

    subgraph Registry["Private Account Registry, Locks &amp; Subscription Adapters"]
        SUBJSON["~/.config/opencode-companion/subscriptions.json<br/>+ sibling subscriptions.lock (0600, blocking API_TIMEOUT+2)<br/>+ chatgpt-accounts.json · api-key-usage/‹cache›-‹id16›.json (60 s TTL)"]
        SUBPY["scripts/oc_subscriptions.py<br/>ADAPTERS · load · accounts · status · billing_account (credential_id join)<br/>conform · read_usage · read_all · snapshot · switch_account · declare_neon"]
        API["scripts/oc_usage_api.py<br/>active_api_key (in-memory only) · read_provider (cache/backoff + meter wake)"]
        ADAP["External HTTP &amp; Ledger Adapters<br/>oc_usage_{kimi,zai,grok,openrouter,ollama,opendesign,go,cmdcode,ledger}.py"]
        NAT["Native Account Readers<br/>oc_usage.py (Claude OAuth/frames: account_usage · ClaudeMeterRead; NOT oc_claude_usage.py!)<br/>chatgpt_accounts.py (public list index 0, never /api/credential) · oc_usage_neon.py"]
    end

    subgraph Billing["Unified Consumers (Zero Hardcoded Provider/Family Tables)"]
        RUNACC["scripts/oc_running_accounts.py<br/>session_pool · build_running_json over active Room rows + 3 globals<br/>(plan_labels · claude_default_label · chatgpt_active_label)"]
        ROOM["Room.sessions(running=True) · oc_running.collect_running"]
        BILLPLUG["plugins/billing-identity.ts -> billing-identity/YYYY-MM-DD.jsonl"]
        POS["oc_posture.py &amp; oc_seat_posture.py"]
        VIEWU["oc_view_usage.py &amp; allocator_status.py"]
        USGREP["usage_db_report.py &amp; usage_db_{sources,refusals}.py"]
        PANE["transcription-pane/pane_tokens.py"]
        PCHK["scripts/oc_provider_check.py"]
    end

    APJ --> APY & BILLPLUG
    TRJ --> TRY --> APY
    SUBJSON <--> SUBPY
    APY --> SUBPY & RUNACC & POS & VIEWU & USGREP & PANE
    TRY --> PCHK & USGREP
    SUBPY --> API --> ADAP
    SUBPY --> NAT
    SUBPY --> POS & PCHK
    ROOM --> RUNACC
    SUBPY -.->|"plan_labels / defaults"| RUNACC
    BILLPLUG -.->|"joined by billing_account(integration, credential_id)"| SUBPY
    BILLPLUG -.->|"day files"| USGREP
```

---

## 2. Account switching, default selection, and OAuth renewal seams

```mermaid
flowchart LR
    subgraph ENTRY["CLI &amp; Manager App Switch / Renewal Entry Points"]
        SUB_SW["oc_subscriptions.switch_account(ref, mode, expected_active)<br/>SWITCHES = {'claude': _switch_claude, 'chatgpt': _switch_chatgpt}; neon handled inline"]
        APP_CC["Manager App (server.py:_claude_accounts_route)<br/>/api/claude/accounts · /account-default · /account-switch(/cancel) · /account-renewal<br/>claude_accounts.AccountSwitch + claude_renewal.LoginRenewals (RAM _attempts!)"]
        APP_GPT["Manager App ChatGPT Switch<br/>transcription-pane/chatgpt_switch.py:ChatGptSwitch<br/>(operation-id state file + idempotency)"]
    end

    subgraph CLAUDE_SW["Claude Account Selection, Guarded Restart &amp; OAuth Renewal"]
        CC_NEW["mode='new_work' -> oc_claude_accounts.use(label)<br/>Requires host health default_account_switch; conflict check via expected_active;<br/>selector readback proof via scripts/claude_headless/accounts.py (claude-account.json)"]
        CC_MIG["mode='migrate' (CLI): returns manager_action ONLY<br/>(prints 'oc.sh claude_restart --account L --close-idle'; never restarts)<br/>App AccountSwitch.switch: writes claude-account-switch.json + RestartControl flock gate,<br/>spawns oc_claude_restart.py --_worker --close-idle --resume ‹newest host Manager›<br/>(liveness via /proc/‹pid›/stat start time; cancel only while waiting)"]
        CC_REN["Claude OAuth Renewal<br/>1. Automatic: oc_usage.trigger_claude_renewal -> claude-usage/‹sha›.renewal.json+.lock<br/>   (TTL 180 s, retry 60 s) -> detached oc_usage.py --refresh --json<br/>2. Interactive App: LoginRenewals.request(start|paste|close) PTY flow in server RAM<br/>   (browser flowId; pane restart loses attempt; except Exception -> phase=failed)"]
    end

    subgraph OTHER_SW["ChatGPT, Grok &amp; Neon Activation / Renewal"]
        GPT_SW["ChatGPT mode='activate' -> oc_chatgpt_accounts.use_account<br/>App ChatGptSwitch -> OpenCode POST /api/credential/‹id›/activate + verify<br/>Codex OAuth refresh: oc_usage.py codex_login lock + auth.json.usage-pending.json + .bak<br/>(no retry on possibly rotated refresh token)"]
        WAKE["Generic Meter Wake &amp; Grok Rotation<br/>oc_usage_wake: meter-wake/‹provider›-‹hash12›.wake.json+.lock<br/>(TTL 240 s, cooldown 900 s, done-hold 60 s)<br/>oc_usage_grok: 1 tiny OpenCode call on active xAI credential triggers OpenCode rotation"]
        NEON_SW["Neon (Manual Only)<br/>mode='manual': instructions 'agy acp --login' (no auth change)<br/>mode='record': declare_neon() stamps selected_at in subscriptions.json only"]
    end

    SUB_SW -->|"claude:new_work"| CC_NEW
    SUB_SW -->|"claude:migrate"| CC_MIG
    SUB_SW -->|"chatgpt:activate"| GPT_SW
    SUB_SW -->|"neon"| NEON_SW
    APP_CC -->|"account-default"| CC_NEW
    APP_CC -->|"account-switch / cancel"| CC_MIG
    APP_CC -->|"account-renewal"| CC_REN
    APP_GPT --> GPT_SW
    CC_NEW -. "expired OAuth" .-> CC_REN
    GPT_SW -. "meter wake" .-> WAKE
```

---

## 3. Subscription providers, private files, locks, and refusal owners (`28dab6a91`)

| `meter_id` (`allocator-providers/2`) | OpenCode `call_provider` | Family | Credential / meter / switch seam | Notes |
|---|---|---|---|---|
| `claude` | `anthropic` | `claude` | `oc_usage.account_usage` / `_shared_claude_usage` (`oc_usage.py:953, 1098`; `oc_claude_usage.py` is a separate raw JSONL token-usage reporter); `claude_headless/accounts.py` (`.oauth_refresh.lock`, `claude-account.json`) | Multi-login (`keep_login`); switch modes `new_work` (default selector), `migrate` (CLI returns `manager_action`; App `AccountSwitch.switch` spawns restart worker). |
| `chatgpt` | `openai` | `chatgpt` | `chatgpt_accounts.py` (`chatgpt-accounts.json`, public list index 0, `chatgpt-usage-<sha16>.json`) + `billing-identity.ts` | Multi-login (`follow_active`); switch mode `activate` (`oc_chatgpt_accounts.use_account` / `ChatGptSwitch`); Codex refresh uses `auth.json.usage-pending.json` + `.bak`. |
| `grok` | `xai` | `grok` | `oc_usage_grok.py` + `billing-identity.ts` | Direct-on-purpose (`xai` has no proxy `baseURL`); renewal via `oc_usage_wake` + 1 tiny OpenCode call on active xAI credential. |
| `kimi` | `kimi-code-plan-global` | `kimi` | `oc_usage_kimi.py` | Single account (`main`); `parse_account_filter` resolves both names. |
| `zai` | `zai-coding-plan` | `glm` | `oc_usage_zai.py` | Single account (`main`); peak clock in `allocator-providers.json`. |
| `opencode-go` | `opencode-go` | `go` | `oc_usage_go.py` + `billing-identity.ts` | `billing_account` keeps `'go'` or `'cred_...'`; `refusal_default_account: "main"`. |
| `ollama` | `ollama-cloud` | `ollama` | `oc_usage_ollama.py` | Single account (`main`). |
| `commandcode` | `commandcode` | `cmdcode` | `oc_usage_cmdcode.py` | Single account (`main`). |
| `opendesign` | `opendesign` | `opendesign` | `oc_usage_opendesign.py` (Vela control login) | Single account (`main`). |
| `openrouter` | `openrouter` | `openrouter` | `oc_usage_openrouter.py` + `billing-identity.ts` | Credential key; balance-only (`rate_meter` null); cash route. |
| `neon` | `antigravity` | `neon` | `oc_usage_neon.py` (see [opc-neon-usage.md](opc-neon-usage.md)) | Multi-login; manual sign-in (`agy acp --login`) + `declare_neon` declaration only; no transport route. |
| `ledger` | *(derived)* | *(derived)* | `oc_usage_ledger.py` (read-only `usage.sqlite`) | `ledger_estimate` fallback. |

- **Private files & locks:** `subscriptions.lock` (`oc_usage_api.py:287-301`, 0600 blocking `API_TIMEOUT+2`), `api-key-usage/<cache>-<id16>.json` (60 s TTL, `:30-33, 265-266`), `claude-usage/<sha>.renewal.json`+`.lock` (`oc_usage.py:1178-1311`), `meter-wake/<provider>-<hash12>.wake.json`+`.lock` (`oc_usage_wake.py:54-58, 127-233`), `claude-account-switch.json`+`.log`+`<stem>-<opid>.control.json`+`.lock` (`claude_accounts.py:70-71, 426`; `restart.py:92-140`), Codex `auth.json.usage-pending.json`+`.bak` (`oc_usage.py:53-55, 260-360`), `chatgpt-accounts.json`+`chatgpt-usage-<sha16>.json` (`chatgpt_accounts.py:62-80`).
- **Deliberate policies (preserved):** Neon standing/background exclusion (`scripts/background_seat_policy.py`), company-facing Chinese-model exclusion (`allocator-providers.json` `rules.no_chinese` + `oc_view_research.company_facing`), cash-route admission (`oc_allocator_compile.py`), pricing vs launch eligibility separation (`usage_db_prices.py` + `oc_allocator_price.py`), and model-maker vs subscription family separation.
- **Running-session attribution:** `oc_running_accounts.py` reads active `Room.sessions(running=True)` plus only three global account/config reads (`plan_labels`, `claude_default_label`, `chatgpt_active_label`); missing session facts stay `null`. `billing_account(integration, credential_id)` (`oc_subscriptions.py:722-747`) joins `billing-identity.ts` day files by saved `credential_id`.
