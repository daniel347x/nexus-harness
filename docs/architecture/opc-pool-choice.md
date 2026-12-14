# Pool choice: a DeepSeek pool's room left, from the provider's answer to the seat a start takes

**Beacon tag:** `opc-pool-choice`. Neighbours: `opc-allocator` ([opc-allocator.md](opc-allocator.md): the chooser's callers, the ladder policy, the allocator's closure rows and its own ledger of guesses), `opc-provider-billing` ([opc-provider-billing.md](opc-provider-billing.md): every subscription adapter, the account switches and the billing seams), `opc-usage-store` ([opc-usage-store.md](opc-usage-store.md): the `usage.sqlite` ledger, its schema and timers) and `opc-allocator-agent` (`oc.sh posture`, in [opc-allocator.md](opc-allocator.md)).
**Code pin:** `28dab6a910b22852c71fc774cf05a14f3e9d78cb`. This is the code as it is; it draws no planned fix.

**Primary code owners:** the four pool adapters (`scripts/oc_usage_go.py`, `scripts/oc_usage_cmdcode.py`, `scripts/oc_usage_opendesign.py`, `scripts/oc_usage_ollama.py`) behind `scripts/oc_usage_api.py` (`read_provider`); the ledger sample (`scripts/usage_db_quota.py`: `sample`, `pace_report`); the reading (`scripts/oc_posture.py`: `read_logins`, `login_line`, `family_table`, `_band`); the chooser at a start (`scripts/oc_seat_posture.py`: `read_bands`, `step_down`); and `scripts/allocator_providers.py` (`deepseek_pools`) over `config/allocator-providers.json`.

**The pools.** `config/allocator-providers.json` marks four subscription families `deepseek_pool`: `ollama`, `go`, `cmdcode` and `opendesign`, each one account (`main`).

## 1. One pool's room left, end to end

```mermaid
flowchart TD
    API["The provider's own API, read-only, with the saved credential<br/>Go and Command Code: OpenCode's saved key · Open Design: the Vela control login (~/.amr/config.json)<br/>Ollama: its API key"]
    Parse["The adapter's parse: windows in the provider's own unit<br/>percent (Go) · plan credits (Command Code, Open Design) · USD (Ollama)<br/>used · limit · remaining · percent_used · resets_at<br/>a missing counter is unknown, never zero"]
    Cache["oc_usage_api.read_provider<br/>api-key-usage/‹cache›-‹id16›.json: a 60 s cache; a failure is the reading's status<br/>then oc_usage_wake.after_read (the stale-meter wake)"]
    Usage["oc.sh usage --json -> oc_subscriptions.read_all() -> read_usage(ref)"]
    Sample["usage_db_quota.sample: the usage-db-sample timer, every 5 minutes (and each 15-minute build)<br/>runs bash oc.sh usage --json (180 s) and stores the envelope<br/>usage.sqlite: quota_readings"]
    Pace["usage_db_quota.pace_report<br/>every window's pace from the database, no live reading<br/>estimated_percent_used · burn_per_hour h1 / h6 · resets_at · observed_at"]
    Logins["oc_posture.read_logins: one row per login and window<br/>used = estimated_percent_used, else used_percent<br/>stale past 15 minutes (STALE_AFTER) or a status not ok: used and burn read unknown<br/>login_line = max(95 - used, 0) / hours_left (AIM = 95)"]
    Table["oc_posture.family_table, per family and window<br/>ratio = burn_h6 / line · band = _band(ratio, the fresh logins, 95, peak_now)<br/>the family's band: the worst of its windows"]
    Posture["oc.sh posture --json: build_posture -> families[].band<br/>(a live run also writes started spikes to alloc_spikes)"]
    Bands["oc_seat_posture.read_bands: one subprocess, 25 s<br/>(family -> band), its time, None · or (None, None, why it failed)"]
    Step["oc_seat_posture.step_down(agent, closed, ladders, bands=...)<br/>among the helper ladder's seats whose family is a DeepSeek pool:<br/>walls and the program's closures are blocked,<br/>then the coldest by {cold: 0, on line: 1, hot: 2}, unknown last<br/>with no bands: the ladder's refusal order"]
    Seat["The seat a start takes<br/>(oc_seat.helper_seat / worker_seat and the other callers drawn in opc-allocator.md)"]

    API --> Parse --> Cache --> Usage --> Sample --> Pace --> Logins --> Table --> Posture --> Bands --> Step --> Seat
```

**The band is a pace, not a reading of room left.** A login's line is the rate in points an hour that would land it on the aim (95 % used) at its reset: `max(95 - used, 0) / hours_left`. A window's ratio is its six-hour burn rate over that line, and `_band` reads: `wall` when every login with a reading is within 3 points of the aim or at 100 %; else `cold` under 0.7, `on line` up to 1.3, `hot` above (`COLD_BELOW`, `HOT_OVER`, `WALL_MARGIN`, `AIM`, `scripts/oc_posture.py`); in a family's peak hours a band other than hot reads one hotter. A window with no line has no band; one with no room left on its line and a burn still running reads hot.

## 2. What each pool's adapter reads and normalizes (at `28dab6a91`)

| Pool | What the adapter reads | What it normalizes |
|---|---|---|
| `go` (`parse_go`) | `GET https://opencode.ai/inference/go/v1/usage` | `usage.{rolling, weekly, monthly}`: `percent` (0 to 100, else unknown), `resetsAt`, status `ok` or `rate-limited`; three windows in percent, limit 100 |
| `cmdcode` (`parse_cmdcode`) | `GET /v1/billing/credits`, `GET /v1/usage/summary`, and about monthly `GET /v1/billing/subscriptions` | the five-hour and weekly windows in plan credits (`used`, `cap`, `resetAt`, `exceeded`); the monthly window only from this read's used and remaining together, else unknown with a note; purchased and free credits never count toward the windows |
| `opendesign` (`parse_opendesign` over `_read_control`) | `GET /api/v1/workspaces/current`, then `GET /api/v1/billing/summary`: the app's funding check for `deepseek-v4.1-flash` | after a strict shape check, the Coding Plan windows in credits (five-hour, weekly) with their reset mode; the separate subscription and recharge wallets in USD; with no monthly window the monthly ledger reading stays an estimate |
| `ollama` (`parse_ollama`) | `GET https://ollama.com/api/balance` | the monthly dollar allowance (`allowance_usd`, `balance_usd`, `period`), or on a legacy plan its session and weekly windows; purchased credits as a prepaid balance |

## 3. Honest ledger: what is cached, timed or guessed at the pin

- **A start never asks the provider.** `step_down` reads bands from one `oc.sh posture --json --no-view --no-queue` run over ledger rows; behind those rows stand the 5-minute sample timer (and each 15-minute build), the 180 s `oc.sh usage --json` it runs, and the adapters' 60 s cache files.
- **The choice is thresholds over a derived ratio**: 0.7 and 1.3 around a pace line, 3 points for a wall, 15 minutes for staleness, and a peak-hour bump; a family's band is its worst window's.
- **Failures open, not close.** `read_bands` answers no bands on a timeout (25 s), a non-zero exit or unparsable JSON and the start proceeds on the ladder's refusal order, where a missing band is unknown, after measured room and before a wall; `OC_SEAT_POSTURE=off` skips the reading altogether (both in [opc-allocator.md](opc-allocator.md)). A reading past 15 minutes reads unknown, never room.
- **The reading path has a write.** The posture run `read_bands` starts is a live one: it can write started spikes to `alloc_spikes` (`_mark_spikes_started`), and `read_logins` with `read_only=False` can fall back to a writable `pace_report` on an `OperationalError` (the ledger in [opc-allocator.md](opc-allocator.md)).
- **Each adapter keeps its own unknowns**: Go's windows with no valid percent or reset; Command Code's monthly window without both numbers, a window missing from a later read leaving the earlier ones fresh; Open Design's absent monthly window; Ollama's legacy plan.

