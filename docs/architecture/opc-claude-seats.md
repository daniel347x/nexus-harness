# Claude seats: start admission, login selection, D5 quota, caps, and `initialize` readiness

**Beacon tags:** `opc-claude-seats`, `opc-fork-lane`.
**Related diagrams:** [fork lane](opc-fork-lane.md) (`opc-fork-lane`), [Claude host sessions](opc-claude-host-sessions.md) (`opc-claude-host-sessions`), [provider policy and billing](opc-provider-billing.md) (`opc-provider-billing`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Quota and explicit App-act paths updated under [ap:FK68LN], delta pass [ap:QAYD7K] and Dan's confirmation [ap:Q5RXAK], against baseline `7afb18853`.

Every Claude start and resume flows through host-owned admission (`X1` required filler + `X4` readiness check). `claude_headless.accounts.subscription_eligibility` is the one pure owner of subscription eligibility for admission, fork affinity and login watch. Explicit Manager roles (`manager`, `manager_sub`, `manager_fork`, backed by `seat_roles.manager_conversation_roles()`) and the attested `note_writer` App act require weekly utilization **strictly below 99%**, with every reported window below 100% and no extra-usage allowance. Ordinary work retains `claude_quota_seven_day`, its extra-usage behavior and its existing follow-up rules. Seat and fork caps remain unchanged.

The existing App act is explicit at `note_writer.admitted_start`; dispatch forwards it only after App/Dan-door attestation, and `Host.connection` verifies the socket peer and declared act through `attested_peer_unit`. F1 X1 writes nullable `sessions.app_act` once at Claude birth; Room projects it, resumes retain it, forks do not inherit it, and old rows remain NULL without backfill. Neither `sealed_writer`, prompts, model names nor start keys identify the act. Non-App note-writer callers remain ordinary work.

The additive state step and code version are 10, with reader/writer compatibility floors 9 under [ap:KASA11]. The existing `engine.state.schema.ensure` owner applies it; `Store.schema` never lowers a recorded floor. Apply that owner before activating new readers, then warm-restart the Claude host and restart the Manager App. The login-watch timer uses published code on its next invocation; no unit reinstall or unrelated resident restart is required.

## 1. A Claude start's admission (`§3.7`, `§3.8`, F1 LOCK `[ap:8F4HCI]`)

```mermaid
flowchart TD
    APP["Explicit App act<br/>dispatch Dan-door attestation + Host peer/act attestation"] --> S
    S["Claude start or resume<br/>role · recorded app_act · row · parent · model · follow-up"] --> LC{"the one login choice"}
    LC -- "new work · resume · expiry recovery" --> SEL["Store module login: login_selection (§3.8), read once via Room<br/>no row -> refused by name"]
    LC -- "native fork" --> AF{"parent's login & folder recorded, confirmed model == fork's,<br/>folder engine names parent's account, profile answer names<br/>parent's recorded scope, and subscription room in usage answer?"}
    AF -- "yes: reuse those answers (no second read)" --> R
    AF -- "no, or no answer: named" --> SEL

    SEL --> ID{"engine report in that folder<br/>(claude auth status --json, exit 0, apiProvider=firstParty):<br/>signed in on claude.ai, Max, email matches selected account?"}
    ID -- "no: refused by name" --> N["nothing written · nothing spawned"]
    ID -- "yes" --> Q["ONE read of folder's stored sign-in, held in memory for this act only:<br/>same token bytes sent to provider usage answer + profile answer<br/>(never stored; fork makes at most two such reads)"]
    Q --> B{"profile answer's account.uuid / organization.uuid<br/>== admitted scope (login_selection.scope or parent's login_scope)?"}
    B -- "another scope: refused by name (every act, follow-up too)" --> N
    B -- "no answer or missing identifier: quota is not known" --> R
    B -- "yes" --> R{"accounts.subscription_eligibility<br/>Manager roles and note_writer: strict 99%, subscription only<br/>ordinary work: configured line and existing extra-usage rules<br/>unknown quota: subscription-only refuses, ordinary follow-up warns"}
    R -- "refused: exit 6, named" --> N
    R -- "admitted" --> T["ONE BEGIN IMMEDIATE tx (F1 X1 required filler, Rule 7):<br/>self-fork caller re-read (close, generation, binding, role);<br/>count open concurrency_capped rows (cap 50) & caller's open manager_fork rows (limit 12)<br/>from scripts/.oc_config.json read at act;<br/>write login, login_dir, admitted login_scope, row, context_target, birth-only app_act, binding_sha256"]
    T -- "check fails, cap 50 (exit 7), or fork limit 12: named & listed" --> N
    T -- "committed" --> P["spawn (fork: whole-conversation fork);<br/>if exec call itself raises, host closes row"]
    P --> I{"F1 X4 at readiness: initialize reply's account.email (email comparator)<br/>and stored_login_organization_uuid (byte-for-byte) == admitted scope?<br/>(unconditional at-rest check on every start, resume, and adoption)"}
    I -- "yes" --> W["host may write generation's first input<br/>(X3 / X4 / X15 hold subscription-only rows to one input per generation)"]
    I -- "another account/org or missing key" --> E["host ends process & refuses by name:<br/>new start closed (claude-host) · resume left open"]
```

## 2. Login-watch tables (`login` store module) and Dan `[ap:HAOAN5]` simplifications

- **`login` module in `engine.sqlite3` (read via `Room`):**
  - `login_selection`: one-row selected login + `scope` (`<account.uuid>/<organization.uuid>`), updated only through the live host's `use_account` inside `account-transition.lock`'s shared side (`accounts.commit_selection`).
  - `login_signins`: recorded `signed_in_at` written by our own login act (advance age reminder).
  - `login_watch_registry` (singleton) and 4-state `login_watch_health` (`status IN ('ready', 'signed_out', 'expired', 'unknown')`, `checked_at`, `login_expires_at`, `detail`; atomic per-login delete on registry failure).
- **Removed by Dan `[ap:HAOAN5]` & F1 LOCK `[ap:8F4HCI]`:**
  - Zero 5-minute `'unknown'` delay column on `login_watch_registry`/`login_watch_health` (`claude-renewal.js` shows `'sign-in health unknown'` immediately over `Room.login_watch_health()`, keeping advance expiry warning via `login_expires_at`/`signed_in_at`).
  - Zero mid-run spending-scope analysis (Fork (1) removed whole; unconditional D5 preflight + `initialize` account/org checks stay active on every start).
   - Zero `quota_frames`, zero annual Claude meter / `setup-token` / `annual_enrollment.py`, zero `start_lock` / `quota_guard` / `launch_preconditions` / `account-selector.lock` / `claude-account.json` selector file.

## 3. Login-watch recovery consumes the same policy

Sign-in failure remains login-wide. Quota exhaustion is evaluated from the same normalized provider metrics for each session's recorded `role` and `app_act`; ordinary exhaustion alone cannot move an eligible note-writer. Ordinary selected-login recovery still prefers a subscription-eligible ordinary peer. Privileged recovery checks the selected target under its own policy and, when necessary, selects a peer through the same policy and existing `use_account` CAS; it reads the committed selection back through Room. The existing primary Manager notice-only behavior, ordinary extra-usage behavior and missing-configuration behavior remain unchanged.
