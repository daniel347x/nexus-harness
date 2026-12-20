# Manager App surface: HTTP routes, Dan door admission, metadata, tokens, marks, and browser JS

**Beacon tags:** `opc-app-surface`, `opc-pane`, `opc-marks`.
**Related diagrams:** [Manager](opc-manager.md) (`opc-manager`), [Programs](opc-programs.md) (`opc-programs`), [V2 in-process observation](opc-v2.md) (`opc-v2`), [agents and prompts](opc-agents-prompts.md) (`opc-agents-prompts`), [runtime code](opc-runtime-code.md) (`opc-runtime-code`).
**Status:** Replaced whole against merged `2a578068a` source (`transcription-pane/{server,start.sh,app_room_hub,app_metadata,pane_tokens,note_writer,claude_accounts,claude_renewal,chatgpt_switch,claude_glance,standing_agents,dictation,marks,glimpse_client,view_roots,cloudflare_access,backup_status,native_status}.py`, `scripts/engine/app/{schema,pairings,fillers}.py`, `transcription-pane/static/*.js`, `scripts/systemd/oc-manager-app.service`). §1/§2 updated in place for `[ap:8N52GQ]` rev 6 (stateless selected-session `GET /api/opencode/models?id=<sid>` resolving native `Location` via `oc_session` → `oc_models(directory=...)`, session-scoped `app.js` `state.ocModelsForSid` discovery, repaired `Model.Ref`/`204` `POST /api/opencode/model`, and truthful requested readback with honest `NULL` effort). Seams `pending final changed-dependency check`: `B1 C3` (`server.py`, `note_writer.py`), `App consumer [ap:SSQI4H]` (`pane_tokens.py`, `app_metadata.py`, `config/workflowy_pointers.toml`), and `account-switch [ap:UC8EUD]`. The `/api/usage` reader in §1 and §2 was checked against the current source at `97c972d16`.

The Manager App runs as **one** system unit (`oc-manager-app.service` (`Type=notify`, `NotifyAccess=main`) → `transcription-pane/start.sh serve` → `memory_cap_host.py` → `service_env.py --service manager-app` (forwards `NOTIFY_SOCKET`) → `server.py` on `:9911`, emitting `READY=1` after bind and startup state init, actor `app:oc-manager-app`). Every remote write is admitted through **one** verified Dan door (`engine/app/pairings.py::is_dan_door`), every managed-state read opens a short stateless `Room` (`app_room_hub.open_room()`), and `/v2` / `/api/v2/*` dispatch in-process inside the same server.

## 1. Door admission (`F4`), `:9911` HTTP surface, and stateless service modules

```mermaid
flowchart TB
    subgraph CLIENTS["Desktop (/) & Phone (/m) Browser Clients (transcription-pane/static/*.js)"]
        UI_SHELL["app.js · m.js · sessions.js · pairing.js · app-metadata.js<br/>browser-storage.js · standing-agents.js · desk-history.js"]
        UI_TOOLS["dictation.js · refine-{settings,core,view}.js · note-editor.js<br/>glimpse.js · view-history.js · marks.js · item-stars.js · tokens*.js<br/>account-switch.js · chatgpt-accounts.js · read-aloud.js · boom.js"]
    end

    subgraph DOOR["Verified Dan Door & Pairing Authority (F4 · scripts/engine/app/)"]
        CF["transcription-pane/cloudflare_access.py<br/>verifies Cloudflare Access JWT -> cloudflare_access:‹email›"]
        PAIR["scripts/engine/app/pairings.py (app_pairings table)<br/>is_dan_door(): cloudflare_access:‹email› | paired:‹credential_id›<br/>request_pairing · approve_pairing · finish_pairing · revoke_pairing"]
        F4["scripts/engine/app/fillers.py · X14<br/>x14_record_door_and_provenance() -> messages(door, original_text, reply_segments_json, author_kind)"]
    end

    subgraph SRV["oc-manager-app.service · transcription-pane/server.py (:9911 · 90 /api/* routes)"]
        R_CORE["Core & Session Presses<br/>/api/send · /api/launch-manager · /api/session/close · /api/program-seal<br/>/api/claude/{sessions,turns,glance,control,context,open-sessions,reconnect,rename,subagents}<br/>/api/claude/{accounts,account-default,account-switch,account-renewal}<br/>/api/chatgpt/{accounts,account-switch,usage} · /api/neon/sessions<br/>/api/opencode/{models,model,programs,glance,events,context,inspect}"]
        R_VIEW["Observation, Metadata & Tools<br/>/api/app/metadata (app_metadata.py, pure static ETag + models.efforts) · /api/tokens (pane_tokens.py)<br/>/api/marks/* · /api/item-stars · /api/pins · /api/bookmarks · /api/view/roots<br/>/api/glimpse/* (glimpse_client.py) · /api/dictation · /api/note-writer (note_writer.py)<br/>/api/read-aloud/* · /api/standing-agents · /api/desk/{explain,history} · /api/boom<br/>/api/backup/status · /api/native/status · /api/history/* · /api/pane-quiet<br/>/api/usage (Handler._usage_route, GET only: one oc.sh usage --json [--account] child per request)"]
        R_V2["In-Process V2 Namespace (/v2, /api/v2/*)<br/>delegates to manager-v2/server.py::dispatch() (see opc-v2.md)"]
    end

    subgraph BACK["Authoritative Backends"]
        ROOM[("engine.sqlite3 · app_room_hub.open_room()<br/>Room (I-4) + Store.write (app, mark, state)")]
        ENG["Claude/Neon Host (claude_live.py · claude_glance.py)<br/>OpenCode :4096 (opencode_programs.py) · usage.sqlite (pane_tokens.py)<br/>history/archive.sqlite3 (history_archive.py) · NEXUS (glimpse_client.py)<br/>oc.sh usage child: Room.login_selection + claude auth status + accounts.read_bound_usage_and_profile (60 s memo per stored token)"]
    end

    UI_SHELL & UI_TOOLS --> CF & PAIR --> R_CORE & R_VIEW & R_V2
    R_CORE --> F4 --> ROOM
    R_CORE & R_VIEW & R_V2 --> ROOM & ENG
```

## 2. Attested App acts (`config/field_ownership.toml` `app:oc-manager-app`) & pending seams

- **Desktop OpenCode picker & switch (`[ap:8N52GQ]` rev 6):** `/api/opencode/models?id=<sid>` (stateless `GET`-only branch inside `server.py::_opencode_route`, `Cache-Control: no-store`, requiring exact `id` query parameter with `400 schema` on missing/blank/extra keys including browser-supplied `directory`; unlisted `POST /api/opencode/models` is rejected `404` by outer `_admit_write` and `HEAD` returns `405`; unverified remote callers receive `403 verified_door_required`) resolves the selected session's actual native `Location` via `oc_client.oc_session(sid)["location"]["directory"]` into `oc_client.oc_models(directory=...)` with zero default-Location fallback (`404 opencode_session_not_found`, `400 invalid_argument`, `503 opencode_location_unavailable`, `404 opencode_location_not_found`, `503 opencode_models_unavailable` on absence/error; `200 {schemaVersion: 1, backend: "opencode", session, directory, models}` on success including legitimate empty catalogs) while `/api/app/metadata` (`app_metadata.py`, commit-pinned ETag) stays pure static config owning `models.efforts.{canonical,labels}`. Desktop `app.js` loads `/api/opencode/models?id=<sid>` lazily via `opencode-manager.js::request('models?id=…')` only on OpenCode Manager adoption (`acceptOpenCodeManager`) and `#opencode-refresh` (`refreshSelectedSession`), binds results to ephemeral `state.ocModelsForSid`, synchronously cancels and clears prior choices on Manager change or leaving OpenCode, validates sequence/abort/active-target/`data.session === sid` after every await, populates `#opencode-model` and per-model `#opencode-variant` (`Default` + `native variants ∩ canonical`), submits via `POST /api/opencode/model` (`_opencode_model_route` → `oc_client.oc_switch_model` sending `Model.Ref` and accepting empty `204 No Content`), and renders truthful requested-vs-confirmed readback in `#opencode-effective` and `#dictation-details-model` (`dataset.state='recorded'` for unconfirmed `requested_model`, treating `sessions.effort = NULL` honestly as unrecorded rather than `Default`, using exact selected-session identity).
- **Usage reader (`GET /api/usage`, `Handler._usage_route`):** GET only (`405` otherwise). Each request runs `/bin/bash ‹published scripts/oc.sh› usage --json`, adding `--account ‹label›` when the query names one (a bare label means Claude). CLI exit 0 or 1 with strict JSON on stdout returns HTTP `200` with that answer, for every provider; any other exit or unparseable stdout follows the existing error path. There is no server cache or last-good answer. The child (`oc_usage.main` → `claude_accounts_usage` / `account_usage` → `claude_usage`) reads `Room.login_selection` through a short `Store.reader()`, then per enrolled Claude login `accounts.auth_status` and `accounts.read_bound_usage_and_profile` (classification before the 60 s memo, `opc-claude-seats.md` §1). Lapsed access reports `not_known`, `needs_login=False`, `access='lapsed'`; grant-expired reports `auth_needed`. Without `--account` the child also reads ChatGPT and registered providers. Browser consumers: desktop `sessions-quota.js` `createQuotaBar` (every 60 s while visible, `refresh=1` on click), phone `m.js` `phoneReadUsage`, and `account-switch.js` `readQuota` (`?account=‹label›`). The separate existing envelope gap remains: these consumers require `schemaVersion: 1`, `backend: "usage"`, while the route returns the raw CLI object; `refresh=1` / `renew=1` are not forwarded.
- **15 declared `app:oc-manager-app` acts:** `own_failure`, `mail`, `close`, `seal`, `reopen`, `pause`, `pairing`, `new_manager`, `interrupt`, `account_default`, `account_switch`, `login_renewal`, `chatgpt_switch`, `effort`, `resume`.
- **Stateless adapters:** `app_room_hub.open_room()` serializes short `Store.reader(raise_on_stale=True)` opens under `pane_room.SQLITE_READ_LOCK`; `app_room_hub.engine_status()` queries `systemctl show oc-engine` live; `standing_agents.py` reads `Room` + engine status per request.
- **Active seams (`pending final changed-dependency check`):**
  - `B1 C3`: `transcription-pane/server.py` and `transcription-pane/note_writer.py` one-shot writer integration.
  - `App consumer [ap:SSQI4H]`: `transcription-pane/pane_tokens.py`, `transcription-pane/app_metadata.py`, and `config/workflowy_pointers.toml`.
  - `account-switch [ap:UC8EUD]`: `transcription-pane/static/account-switch.js` cancel-button cleanup.
