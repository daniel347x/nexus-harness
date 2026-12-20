# Claude seats: start admission, login selection, D5 quota, caps, and `initialize` readiness

**Beacon tags:** `opc-claude-seats`, `opc-fork-lane`.
**Related diagrams:** [fork lane](opc-fork-lane.md) (`opc-fork-lane`), [Claude host sessions](opc-claude-host-sessions.md) (`opc-claude-host-sessions`), [provider policy and billing](opc-provider-billing.md) (`opc-provider-billing`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Quota and explicit App-act paths updated under [ap:FK68LN], delta pass [ap:QAYD7K] and Dan's confirmation [ap:Q5RXAK], against baseline `7afb18853`. The subscription policy summary, the stored-credential read and login choice (§1), the `login_selection` writers (§2) and the login watch's act-9 recovery (§3) were re-checked against the current source at `97c972d16` and describe what that code does now, including its known defects; they are not a design.

Every Claude start and resume flows through host-owned admission (`X1` required filler + `X4` readiness check). `claude_headless.accounts.subscription_eligibility` is the one pure owner of subscription eligibility for admission, fork affinity and login watch. Manager conversations (`manager`, `manager_sub`, from `seat_roles.manager_conversation_roles()`) are subscription-only with their own `MANAGER_SEVEN_DAY_LIMIT`, currently `None`: no usage-percent refusal and no extra-usage allowance. Manager forks (`manager_fork`) and the attested `note_writer` App act require weekly utilization **strictly below 99%**, with every reported window below 100% and no extra-usage allowance. Ordinary work retains `claude_quota_seven_day`, its extra-usage behavior and its existing follow-up rules. Seat and fork caps remain unchanged.

The existing App act is explicit at `note_writer.admitted_start`; dispatch forwards it only after App/Dan-door attestation, and `Host.connection` verifies the socket peer and declared act through `attested_peer_unit`. F1 X1 writes nullable `sessions.app_act` once at Claude birth; Room projects it, resumes retain it, forks do not inherit it, and old rows remain NULL without backfill. Neither `sealed_writer`, prompts, model names nor start keys identify the act. Non-App note-writer callers remain ordinary work.

The additive state step and code version are 10, with reader/writer compatibility floors 9 under [ap:KASA11]. The existing `engine.state.schema.ensure` owner applies it; `Store.schema` never lowers a recorded floor. Apply that owner before activating new readers, then warm-restart the Claude host and restart the Manager App. The login-watch timer uses published code on its next invocation; no unit reinstall or unrelated resident restart is required.

## 1. A Claude start's admission (`§3.7`, `§3.8`, F1 LOCK `[ap:8F4HCI]`)

```mermaid
flowchart TD
    APP["Explicit App act<br/>dispatch Dan-door attestation + Host peer/act attestation"] --> S
    S["Claude start or resume<br/>role · recorded app_act · row · parent · model · follow-up"] --> LC{"the one login choice"}
    LC -- "new work · plain resume · login-watch resume (expect_login set)" --> SEL["Store module login: login_selection (§3.8), read once via Room<br/>(accounts.prepare_claude_preflight)<br/>no row -> refused by name"]
    LC -- "native fork · resume of a fork session without expect_login" --> AF{"parent's login & folder recorded, confirmed model == fork's,<br/>folder engine names parent's account, profile answer names<br/>parent's recorded scope, and subscription room in usage answer?"}
    AF -- "yes: reuse those answers (no second read)" --> R
    AF -- "no, or no answer: named (parent login not kept); a same-login selection reuses the parent's answers" --> SEL

    SEL --> ID{"engine report in that folder<br/>(claude auth status --json, exit 0, apiProvider=firstParty):<br/>signed in on claude.ai, Max, email matches selected account?"}
    ID -- "no: refused by name" --> N["nothing written · nothing spawned"]
    ID -- "yes" --> Q["stored-credential read (accounts.read_bound_usage_and_profile):<br/>read_stored_token reads ‹folder›/.credentials.json claudeAiOauth.accessToken (no renewal, never logged)<br/>and keys ONE 60 s memo per exact token (~/.local/state/opencode-companion/claude-usage-memo, flock-held, failures memoized too)<br/>memo hit: the remembered bound answer, stamped memo_age_seconds<br/>memo miss: the live read re-reads the stored token and sends those bytes to GET /api/oauth/profile, then GET /api/oauth/usage<br/>(a fork reads at most two candidates: the parent's folder, then the selected folder only when it differs)"]
    Q --> B{"profile answer's account.uuid / organization.uuid<br/>== admitted scope (login_selection.scope or parent's login_scope)?"}
    B -- "another scope: refused by name (every act, follow-up too)" --> N
    B -- "no answer or missing identifier: quota is not known" --> R
    B -- "yes" --> R{"accounts.subscription_eligibility<br/>Manager conversations: subscription only, no percent line (MANAGER_SEVEN_DAY_LIMIT None)<br/>manager_fork and note_writer: strict 99%, subscription only<br/>ordinary work: configured line and existing extra-usage rules<br/>unknown quota: subscription-only refuses, ordinary follow-up warns"}
    R -- "refused: exit 6, named" --> N
    R -- "admitted" --> T["ONE BEGIN IMMEDIATE tx (F1 X1 required filler, Rule 7):<br/>resume with expect_login: recorded login == expect_login, else login_moved;<br/>self-fork caller re-read (close, generation, binding, role);<br/>start or resume-from-parked: count Room.active_sessions concurrency_capped rows (cap 50)<br/>& caller's active manager_fork rows (limit 12); parked rows hold no slot<br/>limits from scripts/.oc_config.json read at act;<br/>write login, login_dir, admitted login_scope, row, context_target, birth-only app_act, binding_sha256"]
    T -- "check fails, cap 50 (exit 7), or fork limit 12: named & listed" --> N
    T -- "committed" --> P["spawn (fork: whole-conversation fork);<br/>if exec call itself raises, host closes row"]
    P --> I{"F1 X4 at readiness: initialize reply's account.email (email comparator)<br/>and stored_login_organization_uuid (byte-for-byte) == admitted scope?<br/>(unconditional at-rest check on every start, resume, and adoption)"}
    I -- "yes" --> W["host may write generation's first input<br/>(X3 / X4 / X15 hold subscription-only rows to one input per generation)"]
    I -- "another account/org or missing key" --> E["host ends process & refuses by name:<br/>new start closed (claude-host) · resume left open"]
```

## 2. Login-watch tables (`login` store module) and Dan `[ap:HAOAN5]` simplifications

- **`login` module in `engine.sqlite3` (read via `Room`):**
  - `login_selection`: one-row selected login + `scope` (`<account.uuid>/<organization.uuid>`), written only by `accounts.commit_selection` (fixed-target re-check of registry, `claude auth status --json` and an unmemoized `read_provider_profile`, then one versioned CAS in `Store.write('login')`). Two callers reach it: the live host's `Host.use_account` (`resolve_account` first, `account-transition.lock` shared side; admits `role:primary`, `role:allocator`, or `SO_PEERPIDFD`-attested `job:oc-login-watch`) and the restart account switch in `claude_headless/restart.py` (`resolve_account` first, exclusive side, host stopped). A CAS loss raises `selection_moved`; `Host.use_account` returns `committed` or `unchanged`.
  - `login_signins`: recorded `signed_in_at` written by our own login act (advance age reminder).
  - `login_watch_registry` (singleton) and 4-state `login_watch_health` (`status IN ('ready', 'signed_out', 'expired', 'unknown')`, `checked_at`, `login_expires_at`, `detail`). A registry read failure deletes every health row and marks the registry `unknown` in one write; a readable registry prunes unenrolled labels in the same write as the fresh rows.
- **Removed by Dan `[ap:HAOAN5]` & F1 LOCK `[ap:8F4HCI]`:**
  - Zero 5-minute `'unknown'` delay column on `login_watch_registry`/`login_watch_health` (`claude-renewal.js` shows `'sign-in health unknown'` immediately over `Room.login_watch_health()`, keeping advance expiry warning via `login_expires_at`/`signed_in_at`).
  - Zero mid-run spending-scope analysis (Fork (1) removed whole; unconditional D5 preflight + `initialize` account/org checks stay active on every start).
   - Zero `quota_frames`, zero annual Claude meter / `setup-token` / `annual_enrollment.py`, zero `start_lock` / `quota_guard` / `launch_preconditions` / `account-selector.lock` / `claude-account.json` selector file.

## 3. Login-watch health and act-9 recovery (`scripts/oc_login_watch.py::run_once`)

```mermaid
flowchart TD
    TIMER["oc-login-watch.timer (OnBootSec 2 min, OnUnitActiveSec 15 min)<br/>oc.sh login_watch run → oc_login_watch.main → run_once"] --> REG{"accounts.read_registry + enrolled_entries<br/>(claude-accounts.json)"}
    REG -- "unreadable" --> UNK["ONE Store.write('login'): DELETE login_watch_health,<br/>login_watch_registry status 'unknown'; nothing moves"]
    REG -- "read" --> EV["_evaluate_entry, per enrolled login:<br/>accounts.auth_status + validate_engine_auth,<br/>then accounts.read_bound_usage_and_profile (§1's stored-credential read and shared memo)"]
    EV --> CLS["four-state row: auth status unreadable → unknown · engine check fails → signed_out<br/>profile or usage 401/403 → expired · profile, usage or metrics unreadable → unknown<br/>observed scope ≠ enrolled scope → signed_out · otherwise ready, loginExpiresAt verbatim even when past<br/>ready rows keep parse_usage_metrics and the ordinary subscription_eligibility answer"]
    CLS --> W["ONE Store.write('login'): registry 'ready', prune unenrolled labels,<br/>upsert login_watch_health (status, checked_at, login_expires_at, detail)"]
    W --> NOT["notices to role:inbox (Mail.send, act 'notice'): login-config-missing:‹key› ·<br/>login-recover:‹label›:signed-out:‹UTC day› · login-expiring:‹label›:‹loginExpiresAt› ·<br/>signin-age:‹label›:‹signed_in_at› (Room.login_signins)"]
    NOT --> F{"each ready or expired login (identity L): Room.login_selection,<br/>Room.active_sessions(engine='claude', login=L, live=False)<br/>expired: every active session (parked rows excluded) · otherwise: sessions whose own role/app_act policy is exhausted"}
    F -- "no ordinary failure and no affected session" --> NEXT["next login"]
    F -- "role == 'manager'" --> MGR["notice login-recover:‹label›:managers:‹reason›; Managers are never moved"]
    F -- "selected login failed under the ordinary policy" --> SP["select_peer: _pick_recovery_peer (ready peer with subscription room,<br/>lowest seven_day_utilization, enrollment order breaks ties)<br/>→ Host.use_account(label, expected_version) as job:oc-login-watch<br/>→ Room.login_selection read back must equal that peer"]
    SP -- "refused" --> REF["notice login-recover:‹label›:switch-refused:‹code›;<br/>ordinary sessions on this login are skipped"]
    F -- "other non-Manager sessions" --> MOVE
    SP -- "switched" --> MOVE["each non-Manager session: a subscription-only role or act re-checks the selected target<br/>under its own policy and calls select_peer when that target lacks room"]
    MOVE --> RES["_default_u2p5_resume → oc_seat.resume_session (authority first; attested act login_resume,<br/>Claude non-Manager only; login_resume refuses session_parked on any parked row;<br/>Room.session, Room.program for a program session)<br/>→ host resume(expect_login = failed identity, expect_generation)"]
    RES --> HR["Host.resume: prepare_claude_preflight(mode=resume) on the selected login (§1)<br/>→ next_generation X1: login_moved unless the recorded login still equals expect_login;<br/>D5 admission; spawn; X4 readiness"]
    HR --> MAIL["Mail.send notice to the moved session (key login-recover:‹sid›:‹gen›:input, fixed LOGIN_RECOVERY_TEXT),<br/>then a role:inbox notice login-recover:‹label›:‹sid›:‹gen› for the move or its failure"]
```

The watch never reads `Room.recovery_work`; that gate belongs to `oc_session_recover.py` and the host's `next_generation` recovery branch. A `selection_moved` refusal from `Host.use_account` arrives as a host error and is reported as `use_account_refused` (or as a failed move); the comparison of the receipt with `the selection moved` in `select_peer` never matches. Only `role == 'manager'` is held back; `manager_sub` and `manager_fork` sessions are moved through the subscription-only path.

Sign-in failure remains login-wide. Quota exhaustion is evaluated from the same normalized provider metrics for each session's recorded `role` and `app_act`; ordinary exhaustion alone cannot move an eligible note-writer. Ordinary selected-login recovery still prefers a subscription-eligible ordinary peer. Privileged recovery checks the selected target under its own policy and, when necessary, selects a peer through the same policy and existing `use_account` CAS; it reads the committed selection back through Room. The existing primary Manager notice-only behavior, ordinary extra-usage behavior and missing-configuration behavior remain unchanged.
