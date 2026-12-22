# Claude seats: start admission, login selection, D5 quota, caps, and `initialize` readiness

**Beacon tags:** `opc-claude-seats`, `opc-fork-lane`.
**Related diagrams:** [fork lane](opc-fork-lane.md) (`opc-fork-lane`), [Claude host sessions](opc-claude-host-sessions.md) (`opc-claude-host-sessions`), [provider policy and billing](opc-provider-billing.md) (`opc-provider-billing`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** F1 login watch recovery [ap:24QLNS] revision 4 + F1 hold rev 3 ([ap:DDYLG4], LOCK [ap:GJKLY3], Dan M-34786 [ap:IOK0RJ]). `HELD_TO_SUBSCRIPTION_ROOM_ROWS = frozenset({"RESEARCH.explain"})` stays strictly for `X1` subscription-only admission; the one-input-per-generation hold (`X3`, `X4(phase="send")`, `X15`) is deleted whole. F-R1 is settled, G-W is scrapped by Dan, and notice identity is N2.

Every Claude start and resume flows through host-owned admission (`X1` required filler + `X4` readiness check). `claude_headless.accounts.subscription_eligibility` is the one pure owner of subscription eligibility for admission, fork affinity and login watch. Manager conversations (`manager`, `manager_sub`, from `seat_roles.manager_conversation_roles()`) are subscription-only with their own `MANAGER_SEVEN_DAY_LIMIT`, currently `None`: no usage-percent refusal and no extra-usage allowance. Manager forks (`manager_fork`) and the attested `note_writer` App act require weekly utilization **strictly below 99%**, with every reported window below 100% and no extra-usage allowance. Ordinary work retains `claude_quota_seven_day`, its extra-usage behavior and its existing follow-up rules. Seat and fork caps remain unchanged.

The existing App act is explicit at `note_writer.admitted_start`; dispatch forwards it only after App/Dan-door attestation, and `Host.connection` verifies the socket peer and declared act through `attested_peer_unit`. F1 X1 writes nullable `sessions.app_act` once at Claude birth; Room projects it, resumes retain it, forks do not inherit it, and old rows remain NULL without backfill. Neither `sealed_writer`, prompts, model names nor start keys identify the act. Non-App note-writer callers remain ordinary work.

F1 login watch recovery adds no schema step, stored fact or systemd change. After publication, warm-restart the Claude host and then restart the Manager App. The login-watch timer uses published code on its next invocation; no database migration, unit reinstall or unrelated resident restart is required.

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
    ID -- "yes: pass auth.loginExpiresAt verbatim" --> RSA["accounts.read_stored_access<br/>sole reader and classifier of Claude Code's .credentials.json<br/>accessToken + expiresAt -> current / lapsed / grant_expired / not_known"]
    RSA --> OWN["_read_with_owner_reread (sole retry owner)<br/>not sendable -> no request, no memo<br/>401/403 -> re-read once outside any lock<br/>same sendable bytes -> refused; rotated -> one attempt on T2"]
    OWN --> PROF["read_provider_profile: selection, login_flow, enroll<br/>UNMEMOIZED, no lock, at most 2 requests"]
    PROF --> SELA["_selection_access (resolve_account / commit_selection)<br/>strict; lapsed only with accept_lapsed + enrolled scope<br/>enroll and live acceptance remain strict"]
    OWN --> Q["read_bound_usage_and_profile: watch, usage, preflight<br/>60 s memo per exact token, one lock at a time<br/>at most 2 pairs = 4 requests; each pair uses one token<br/>access stamped on return, including old memo hits"]
    Q --> ACCESS{"evaluate_admission_result: preflight.bound.access"}
    ACCESS -- "lapsed: ok_with_warning for every role, act and held row<br/>quota not known until Claude Code refreshes on this start" --> T
    ACCESS -- "grant_expired: login_grant_expired" --> N
    ACCESS -- "current / not_known / absent: existing D5 rules" --> B
    B{"profile answer's account.uuid / organization.uuid<br/>== admitted scope (login_selection.scope or parent's login_scope)?"}
    B -- "another scope: refused by name (every act, follow-up too)" --> N
    B -- "no answer or missing identifier: quota is not known" --> R
    B -- "yes" --> R{"accounts.subscription_eligibility<br/>Manager conversations: subscription only, no percent line (MANAGER_SEVEN_DAY_LIMIT None)<br/>manager_fork and note_writer: strict 99%, subscription only<br/>ordinary work: configured line and existing extra-usage rules<br/>unknown quota: subscription-only refuses, ordinary follow-up warns"}
    R -- "refused: exit 6, named" --> N
    R -- "admitted" --> T["ONE BEGIN IMMEDIATE tx (F1 X1 required filler, Rule 7):<br/>resume with expect_login: recorded login == expect_login, else login_moved;<br/>self-fork parent deletion via Room.purge; generation, binding and role re-read;<br/>start or stopped resume: count Room.running_sessions concurrency_capped rows (cap 50)<br/>& caller's running manager_fork rows (limit 12); stopped rows hold no slot<br/>limits from scripts/.oc_config.json read at act;<br/>write login, login_dir, admitted login_scope, row, context_target, birth-only app_act, binding_sha256"]
    T -- "check fails, cap 50 (exit 7), or fork limit 12: named & listed" --> N
    T -- "committed" --> P["spawn (fork: whole-conversation fork);<br/>if exec call itself raises, host closes row"]
    P -- "Claude Code refreshes lapsed access on its own use<br/>(assumed by Dan M-24021)" --> RSA
    P --> I{"F1 X4 at readiness: initialize reply's account.email (email comparator)<br/>and stored_login_organization_uuid (byte-for-byte) == admitted scope?<br/>(unconditional at-rest check on every start, resume, and adoption)"}
    I -- "yes" --> W["host may write generation inputs<br/>(X1 keeps RESEARCH.explain subscription-only at start &amp; resume; X3 / X4 send / X15 one-input hold deleted)"]
    I -- "another account/org or missing key" --> E["host ends process & refuses by name:<br/>new start closed (claude-host) · resume left open"]
```

## 2. Login-watch tables (`login` store module) and Dan `[ap:HAOAN5]` simplifications

- **`login` module in `engine.sqlite3` (read via `Room`):**
  - `login_selection`: one-row selected login + `scope` (`<account.uuid>/<organization.uuid>`), written only by `accounts.commit_selection` after a fixed-target registry, engine identity and access check, then one versioned CAS in `Store.write('login')`. Selection acts (`Host.use_account`, App `_commit_default`, restart account switch) explicitly accept a lapsed access credential only with the registry's enrollment-verified scope. Current reads still verify live provider identity and scope; grant-expired always refuses. Host selection holds shared `account-transition.lock`; restart holds its exclusive side. A CAS loss raises `selection_moved`. Receipts carry `access`; no new fact is stored.
  - `login_signins`: recorded `signed_in_at` written by our own login act (advance age reminder).
  - `login_watch_registry` (singleton) and 4-state `login_watch_health` (`status IN ('ready', 'signed_out', 'expired', 'unknown')`, `checked_at`, `login_expires_at`, `detail`). A registry read failure deletes every health row and marks the registry `unknown` in one write; a readable registry prunes unenrolled labels in the same write as the fresh rows.
- **Removed by Dan `[ap:HAOAN5]` & F1 LOCK `[ap:8F4HCI]`:**
  - Zero 5-minute `'unknown'` delay column on `login_watch_registry`/`login_watch_health` (`claude-renewal.js` shows `'sign-in health unknown'` immediately over `Room.login_watch_health()`, keeping advance expiry warning via `login_expires_at`/`signed_in_at`).
  - Zero mid-run spending-scope analysis (Fork (1) removed whole; unconditional D5 preflight + `initialize` account/org checks stay active on every start).
   - Zero `quota_frames`, zero annual Claude meter / `setup-token` / `annual_enrollment.py`, zero `start_lock` / `quota_guard` / `launch_preconditions` / `account-selector.lock` / `claude-account.json` selector file.

## 3. Login-watch health and act-9 recovery (`scripts/oc_login_watch.py::run_once`)

```mermaid
flowchart TD
    TIMER["oc-login-watch.timer -> oc_login_watch.main -> run_once"] --> REG{"accounts.read_registry + enrolled_entries"}
    REG -- "unreadable" --> UNK["ONE Store.write('login'): DELETE login_watch_health, registry 'unknown'; nothing moves"]
    REG -- "read" --> EV["_evaluate_entry per login: auth_status + validate_engine_auth,<br/>then read_bound_usage_and_profile(login_expires_at = auth.loginExpiresAt)"]
    EV --> CLS["typed row.access: lapsed -> ready, metrics None, no action; grant_expired -> expired<br/>401/403 after R1 -> expired; auth unreadable -> unknown; engine check fails -> signed_out<br/>provider unreadable -> unknown; scope != enrolled -> signed_out; else ready + metrics"]
    CLS --> W["ONE Store.write('login'): registry 'ready', prune, upsert login_watch_health (five columns)"]
    W --> NOT["role:inbox notices: login-config-missing:key; login-recover:label:signed-out:signin;<br/>login-expiring:label:loginExpiresAt; signin-age:label:signed_in_at"]
    NOT --> TIER{"login-level hard = expired (refused, or grant_expired from row.access)<br/>per-session hard evaluated in Pass 5b: max window >= 1.0 and (subscription-only or no extra-usage room)<br/>soft = policy exhausted, no hard condition; no action = lapsed, unknown, ready with room"}
    TIER -- "no action" --> NEXT["next login"]
    TIER -- "selected login in any action tier (ordinary policy)" --> P5A["Pass 5a FIRST: select_peer -> _pick_recovery_peer<br/>rank 0 known room, by seven_day_utilization; rank 1 lapsed, enrollment order<br/>-> Host.use_account(label, expected_version) -> read back via Room.login_selection"]
    P5A -- "no peer" --> NOPEER["notice login-recover:label:selection-failed:reason:vVERSION"]
    P5A -- "SeatError or StateRefused, read .code" --> SREF["selection_moved: keep newer selection, move nothing this pass<br/>otherwise notice login-recover:label:switch-refused:code:vVERSION"]
    TIER -- "soft" --> SOFT["selection switched by Pass 5a only; ZERO sessions moved"]
    TIER -- "hard for a session" --> P5B["Pass 5b: Room.running_sessions(engine='claude', login=L, live=False)<br/>recorded running rows only"]
    P5B -- "role in manager_conversation_roles" --> MGR["manager and manager_sub are never moved<br/>notice login-recover:label:managers:reason:sid@gen,..."]
    P5B --> ELIG{"ALL: I-9 process alive; not a superseded seat holder; not a Manager conversation;<br/>program open or none; hard for THIS session and (recovery_work owed/due,<br/>or stop_kind waiting/halted, or holder of role:inbox/desk/allocator)"}
    ELIG -- "fails" --> SKIP["skipped; gone rows stay with oc-session-recover / oc-standing-recover"]
    ELIG -- "subscription-only" --> SUB["re-check target under its own policy; select_peer(role, app_act)<br/>when needed; moves still require known subscription room"]
    ELIG -- "ordinary" --> RES
    SUB --> RES["oc_seat.resume_session(expect_login, expect_generation,<br/>live_replacement=True, attested_actor=True): authority first; login-watch refuses session_stopped"]
    RES --> HR["Host.resume: selected-login preflight -> next_generation X1 and atomic carry rows<br/>-> D5 (lapsed -> ok_with_warning) -> spawn -> X4 -> transcript hook (same-file rule)"]
    HR --> OUT["NO LOGIN_RECOVERY_TEXT, NO post-resume Mail: carries + Mail.step continue work<br/>login-recover:label:sid:gen:moved, or :failed:code<br/>login_moved / stale_generation / session_stopped / session_deleted -> skipped, no failure notice"]
```

The watch reads first-class recovery work through `Room.recovery_work` and caches `Room.program` reads per pass. Signed-out and login-level hard notices use `Room.login_signins().signed_in_at`, or `enrolled`; Manager notices use sorted exact generations, selection failures use the CAS version, and moved and failed session keys are distinct. There is no day-based cycle or new notice store.

Lapsed logins remain ready with unknown quota and cause no recovery. Usage reports `not_known`, `needs_login=False`; the App returns HTTP 200 for strict JSON from CLI exit 0 or 1. F-R1 admits the next generation with a warning because that generation is Claude Code's owned refresh act, assumed by Dan M-24021. The next watch pass reads real quota. Subscription-only sessions are not moved onto a lapsed peer until its quota is known.
