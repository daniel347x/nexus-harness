# Claude seats: start admission, login selection, D5 quota, caps, and `initialize` readiness

**Beacon tags:** `opc-claude-seats`, `opc-fork-lane`.
**Related diagrams:** [fork lane](opc-fork-lane.md) (`opc-fork-lane`), [Claude host sessions](opc-claude-host-sessions.md) (`opc-claude-host-sessions`), [provider policy and billing](opc-provider-billing.md) (`opc-provider-billing`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Drafted against locked Destination 2 contracts at `d2/part2 @ 51fe65433` (tree `2d81d715f86ea29a8df7520d7019a8fa7fcab99d`): Design `§9` `[ap:65LCBQ]` (*A Claude start's admission*), F1+F3 LOCK `[ap:8F4HCI]`, Core LOCK `[ap:ZOOST3]`, and Dan `[ap:HAOAN5]`. Pending `10d` final source-edge check against merged `d2/part2` tip.

Every Claude start and resume flows through ONE admission decision in the Claude host (`X1` required filler + `X4` readiness check). Dan's three protections — Claude seat cap of **50**, D5 quota admission (`claude_quota_seven_day`), and Manager fork limit of **12** — are read directly from `scripts/.oc_config.json` and `config/seat_roles.toml` at the act, with zero ambient overrides, zero cached quota frames, and zero client-side pre-checks.

## 1. A Claude start's admission (`§3.7`, `§3.8`, F1 LOCK `[ap:8F4HCI]`)

```mermaid
flowchart TD
    S["Claude start act or resume<br/>arguments: role · --row · parent · fork_from · model · follow-up"] --> LC{"the one login choice"}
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
    B -- "yes" --> R{"D5 rule on bound usage answer or not known<br/>(claude_quota_seven_day from scripts/.oc_config.json + [ap:6932VR]):<br/>new seat & subscription-only refuse on not known · follow-up warns & admits"}
    R -- "refused: exit 6, named" --> N
    R -- "admitted" --> T["ONE BEGIN IMMEDIATE tx (F1 X1 required filler, Rule 7):<br/>self-fork caller re-read (close, generation, binding, role);<br/>count open concurrency_capped rows (cap 50) & caller's open manager_fork rows (limit 12)<br/>from scripts/.oc_config.json read at act;<br/>write login, login_dir, admitted login_scope, row, context_target (CH-F1-1), binding_sha256"]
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
