# Runtime compatibility: the environment each runtime gets, how each is updated, and what an unknown native item does

**Beacon tag:** `opc-runtime-compat`.
Related tags: `opc-runtime-code` (which code a process runs), `opc-claude-restart` (the host's
restart lifecycle), `opc-claude-host-sessions` and `opc-neon-host` (launch and collection),
`opc-opencode-sessions` and `opc-pty` (the OpenCode service's replacement), `opc-engine` and
`opc-desk-delivery` (the minute check and the delivery table), `opc-backup` (the Manager App's
title-bar warning).

This page describes what the code does now. It is not a design. Three runtimes run agents here:
Claude Code (`claude`), Antigravity (`agy`, the Neon sessions) and OpenCode. Each has a native
surface the harness depends on: the environment names it sets and reads, the message types it
emits, its hook events, settings keys, tool names and command-line flags. Paths are relative to
`scripts/` unless they start with another folder.

## 1. The environment each process gets

A service's environment is fixed when it starts and held until its next restart. A native child's
environment is built from its service's at each launch. Since V1a every service start builds its
own environment from named sources, at the one process boundary every start of that service passes:
the systemd user manager's environment, the names `config/native_surface.toml` declares for that
service, a built `PATH`, and what the start itself passes (`service_env.service_environment`,
§1.1). Nothing else is copied, so no name of a calling session reaches a service, whatever a future
version calls it. The other half of this picture — the rule every native child is started with — is
V1b, and reads as §1.3 describes until it lands.

```mermaid
flowchart TB
    subgraph WHO["Who runs a start command"]
        BOOT["Windows logon task → start_after_reboot.sh"]
        AGENT["An agent's own tool shell: oc.sh claude_restart · oc.sh restart · start.sh restart · oc_upgrade.sh"]
        HAND["A start by hand"]
    end

    INV[("config/native_surface.toml<br/>runtime prefixes · service.starter and own · surface env")]

    subgraph BUILD["service_env.service_environment(service): the one builder"]
        M["1 manager: systemctl --user show-environment"]
        S["2 starter: only the names the service declares"]
        B["3 built: PATH"]
        X["4 set: what this start passes"]
        M --> S --> B --> X
    end
    INV -.-> BUILD

    BOOT --> HOSTMAIN
    AGENT --> HOSTMAIN
    HAND --> HOSTMAIN
    HOSTMAIN["claude_host.main: start passes the built env and --env-built;<br/>serve without it re-executes once"]
    HOSTMAIN --> BUILD
    BOOT --> WRAP
    AGENT --> WRAP
    WRAP["service_env.py --service NAME, at each service's own start line:<br/>oc_payload_proxy.sh · start.sh start_server · opencode service commands"]
    WRAP --> BUILD

    BUILD --> HOST["Claude host"]
    BUILD --> PROXY["Payload proxy"]
    BUILD --> APP["Manager App"]
    BUILD --> OCS["OpenCode service"]

    CHILD["service_env.child_environment: the parent's environment<br/>minus every runtime's prefixes and session names"]
    INV -.-> CHILD
    HOST --> CHILD
    CHILD -->|"launch.sanitize_environment, then the profile env, the forced gates,<br/>the login, the bearer, a fresh CC_CONTEXT_*"| CC["claude -p"]
    CHILD -->|"antigravity.build_launch, then _QUOTA_STRIP_ENV,<br/>a fresh AGY_CONTEXT_*, AGY_SCRIPTS"| AGY["agy acp"]
    AGENT -->|"detached children of a command: oc_desk, gitwriter, batch"| CHILD

    CC -->|"marks its tool shells with its session context"| AGENT
    AGY -->|"marks its tool shells with ANTIGRAVITY_*"| AGENT
```

The loop at the bottom is still there: an agent's shell carries its runtime's context. It no longer
reaches a service, because the builder takes only declared names from it.

### 1.1 Each service's start paths

| Service | The one site | What changes |
|---|---|---|
| Claude host | `claude_host.main` | `start` builds `service_environment("claude-host")` (inside its start admission, before the lock), runs the host on the `python3` the built `PATH` resolves, and passes that environment with the private `--env-built`. A `serve` started by any other route re-executes itself once with the built environment, first thing and before any lock, fork or socket. Every route converges here: the queued restart, the App's account switch, the boot script, a start by hand, a scratch host. |
| OpenCode service | `opencode_server.service_env()` | Returns `service_environment("opencode").env`; the throwaway probe server builds the same way with its own four `extra` folders; the boot script's `service start` line and the upgrade's smoke call run `service_env.py --service opencode`. A `service start` typed by hand is the one route no wrapper covers, and `oc.sh native status` names it. |
| Payload proxy | `proxy/oc_payload_proxy.sh`, its launch line | `… memory_cap_host.py python3 ../scripts/service_env.py --service payload-proxy python3 oc_payload_proxy.py …`. Its two callers stop wrapping it, and a `restart` checks the inventory before it stops anything. |
| Manager App | `transcription-pane/start.sh` `start_server` | The wrapper it already had, now `--service manager-app`; a `restart` checks the inventory before it stops the server. |
| The Desk's detached children, the inbox's offer; the boot script's standing call | `oc_desk.py` twice, `memory/gitwriter.py`, `engine/seats/batch.py`; `oc.sh standing ensure` | `service_env.child_environment()`, or `service_env.py --child`: the caller's environment without any runtime's names. |
| Engine keeper, minute check, every timer | systemd units written from `scripts/systemd/` | Unchanged: the unit's environment, plus what `_oc_wsl_env.sh` exports. No caller's. |

`memory_cap_host.py` sits on several of these paths. It only moves the new process out of the
tools control group (`escape_host`) and passes its environment on unchanged. `source_entry.sh`,
the bound entry every production launcher passes through, unsets `PYTHONPATH` and `AGY_SCRIPTS`
and exports `OPC_TARGET_NEXUS_COMMIT`; it removes nothing else.

A restart checks before it stops anything: `service_env.py --check --service NAME` loads the
inventory and builds that service's environment without starting anything (exit 0, or the error and
exit 2). `claude_restart.sh` runs it for every restarting invocation, `transcription-pane/start.sh
restart` and `proxy/oc_payload_proxy.sh restart` run it first, and `opencode_server.py` imports
`service_env` at module import. Each runs in the snapshot it is about to start, and a snapshot does
not change, so what was checked is what starts. This adds no operational refusal: a snapshot that
cannot load its inventory could never have started the service, and today that class is found after
the old process is stopped.

Every service builds its environment from named sources (§1.1). A few probes and one-off children build
the same way outside a service start (`history_restore_proof.py`, `oc_prose_probe.py`,
`claude_headless/stdio_probe.py`, `fork_notice.py`, `annual_enrollment.py`, the tripwire's
`runuser` call).

`oc_warm_handoff_check.main` is the one live proof of this rule: on a throwaway OpenCode service it
plants one fake value per runtime prefix and per session name of the inventory, and the new server,
read from `/proc/‹pid›/environ`, must carry none of them, keep the built `PATH`, `HOME` and XDG
homes, and take the registered `UV_PROJECT_ENVIRONMENT` over the caller's.

### 1.2 One reviewed inventory of names

Every judgement reads one reviewed file, `config/native_surface.toml` (read by
`scripts/native_surface.py`): a runtime's `env_prefixes`, its `env` session entries, and the
surfaces of §3. A name absent from it is kept and passed on. The launch's own hand-kept lists are
gone since V1b. The only hand list left is `_REMOVED_ENV_NAMES` and its prefixes and suffixes in
`launch.py`: not a runtime vocabulary, but the Max-only rule the child rule does not cover.

| Inventory part | Holds | Read by |
|---|---|---|
| `[runtime.*]` `env_prefixes`, surface `env` | Each runtime's namespaces and every environment name a runtime sets for one session | `service_environment`, `child_environment`, `sanitize_environment`, `antigravity.build_launch`, `Runtime.quota_read`, `census._run_in_child`, the observer worker and the Projector child, `rules.unreviewed_envelope_names`, `oc.sh native probe` |
| `_REMOVED_ENV_NAMES`, `_REMOVED_ENV_PREFIXES`, `_REMOVED_ENV_SUFFIXES` | The binding names, the shell adapter's names, auth, provider, base-URL, minimal-mode, budget and turn caps (outside every namespace) | `sanitize_environment`; `_load_profile` refuses a profile that carries one |
| Surfaces `profile_key`, `profile_env` | The maintained profile's settings keys and env names reviewed as starting no hidden work | `launch.ENVELOPE_REVIEWED_PROFILE_KEYS` and `ENVELOPE_REVIEWED_PROFILE_ENV` (views), `collector_envelope`, `rules.unreviewed_envelope_names` |
| Surfaces `frame_type`, `system_subtype`, `hook_event`, `session_update`, `tool`, `readback_key`, `control`, `cli_flag`, `acp_method`, `step_type`, `step_status` | Every native vocabulary a reader matches (§3) | `host.KNOWN_TYPES`, `host.SYSTEM_SUBTYPES`, `antigravity.HOOK_EVENTS`, `controls.CONTROL_METHODS`, `agy_context`'s step views, `native_check`, and the readers |
| Seven Google and Gemini key names | API-key and base-URL overrides | `antigravity._QUOTA_STRIP_ENV`, by the Neon launch and `Runtime.quota_read` |

### 1.3 What a native child is given

**A Claude child** (`launch.build_launch`, then `Host.launch`), in this order:

1. The built host environment (§1.1), whatever its starter had.
2. `sanitize_environment` calls `service_env.child_environment` first: every name any runtime's
   prefixes or session entries claim is dropped. It then drops the Max-only names outside those
   namespaces (`_REMOVED_ENV_NAMES`), and records every dropped name (never a value) as
   `removed_env_names`. Every other name is kept.
3. The maintained profile's `env` block (`config/claude-headless-settings.json`; a resume or a
   fork reuses its stored `settings.json`).
4. `FORCED_LAUNCH_ENV` and `UNRECOGNIZED_MODEL_ENV` where the profile is silent; a Manager's
   `MANAGER_REQUEST_ENV`, or the request environment the snapshot's launch recorded.
5. `accounts.account_environment` sets `CLAUDE_CONFIG_DIR` for the chosen login; then the
   Workflowy bearer, the annual credential's names when one is used, and the shell adapter's
   names (`command_memory_environment`).
6. `collector_envelope` judges the result and the verdict is stored in the launch record.
7. `Host.launch` adds the fresh `CC_CONTEXT_EXECUTION_ID`, `CC_CONTEXT_BINDING` and
   `CC_CONTEXT_HOST_SOCKET`, and on one fork its source-alive name, then spawns.

**A Neon frontend** (`antigravity.build_launch`): the host's `os.environ` through
`service_env.child_environment` — every runtime's names, `ANTIGRAVITY_*` and `AI_AGENT` included —
then the seven Google key names; every dropped name is recorded as `removed_env_names`. It adds
`AGY_CLI_AUTO_COMPACT_OVERRIDE`, the four `AGY_CONTEXT_*` names, `AGY_SCRIPTS` and
`PYTHONDONTWRITEBYTECODE`. Nothing judges what remains. `Runtime.quota_read` (`agy usage --json`)
builds its environment the same way, and adds nothing.

**An OpenCode shell** gets what OpenCode gives it: the server's environment and OpenCode's own
session markers. Nothing here builds or judges it.

## 2. How each runtime is updated

```mermaid
flowchart LR
    subgraph OC["OpenCode: one wrapper, checked before and after"]
        OCU["oc_upgrade.sh VERSION"] --> OCC["--check: a sparse clone of the target tag,<br/>then oc_upgrade_checks.py's contract rows<br/>(a failed row refuses unless --force)"]
        OCC --> OCI["opencode upgrade VERSION, or --binary PATH"]
        OCI --> OCR["restart_oc_server.sh --warm:<br/>probe_candidate_config on a throwaway server with the new binary;<br/>a plugin that fails to load refuses the restart"]
        OCR --> OCM["smoke: the binary and the server report the version;<br/>history.tsv; --rollback"]
    end

    subgraph CL["Claude Code: a wrapper, and the UI's own updater"]
        CLI["claude_version.sh update [VERSION]:<br/>the static checks on the candidate, then claude install;<br/>a red or inconclusive check prints and never refuses"] --> CLL["~/.local/bin/claude repointed:<br/>every new launch runs it, the host's included"]
        CLL --> CLP["the host's next launch sees a new binary identity and<br/>re-proves the stdio channels (a fork also re-proves its fork notice);<br/>neither proof refuses a launch"]
        CLP --> CLS["a smoke by hand, then<br/>claude_version.sh mark-good (prints the verdict), or rollback (freeze, repoint)"]
    end

    subgraph AG["Antigravity: it updates itself; the wrapper only reads"]
        AGU["agy's own updater replaces ~/.local/bin/agy in place"] --> AGH["the first generation on it: the host reads agentInfo.version<br/>and runs the login-structure check once for that version"]
        AGU --> AGC["agy_version.sh check: the static checks on the installed binary,<br/>mode post-install; mark-good keeps a copy, rollback restores one"]
    end

    WATCH["oc-upgrade-watch.timer, Sundays: oc_upgrade_watch.py<br/>installed against newest for OpenCode and Claude Code;<br/>a read-only oc_upgrade.sh --check on a newer OpenCode;<br/>Antigravity's installed sha12 and last verdict recorded"]
    WATCH -.->|"tells the Manager on duty when behind"| OCU
    WATCH -.-> CLI
```

| | OpenCode | Claude Code | Antigravity |
|---|---|---|---|
| Wrapper | `oc_upgrade.sh` with `oc_upgrade_checks.py` | `claude_version.sh` → `claude_version.py`: `status`, `check`, `update`, `mark-good`, `unmark`, `rollback`, `freeze`, `unfreeze`. `check` binds the static checks to one artifact; a version not on disk is staged under a scratch `HOME`, and the real launcher is never touched. `update` checks the candidate and then installs. | `agy_version.sh` → `agy_version.py`: `status`, `check`, `mark-good`, `rollback`. No `update` verb, and no script runs `agy`: Antigravity updates itself. |
| Checked before it is installed | The contract rows (`UP-…`, `WR-…`), every one read from the target's source and its OpenAPI file as text. Nothing runs the candidate. | The static checks of §6.3, read from the candidate's bytes (`check`, and `update` before it installs). A red or inconclusive verdict is printed and never refuses the install. | Nothing before: it has already replaced itself. `agy_version.sh check` reads the installed binary (`mode: "post-install"`). |
| First run, and what is checked before it carries production work | After the install, before the service is replaced: `probe_candidate_config` starts the new binary on a throwaway server. A config or plugin it rejects refuses the restart; the old server keeps running while the new binary is already on disk. | Under the launch lock, before each new generation whose binary identity differs from the one last proved, `Host.prove_stdio` runs the new binary in a credential-free probe. `Host.prove_fork_notice` is reached only for a fork or a resumed fork. Whatever either verdict, that generation then starts on the new binary. | Nothing: its first run is a production frontend or the host's `agy usage` |
| Checked once it is in production | The smoke; by hand `oc.sh cache_check`, `mcp_silence_test`, `prose_probe`; the advisory `UP-19` on the candidate's shell env names | Each generation proves itself: the launch preflight, the `initialize` and effective-settings readback that `rules.collection_refusal` requires, and `NativeSession.root_search_witness` (was the hook called for a `Bash`, `Grep` or `Glob` call). By hand: a quick seat, a fork, a steer, the root-search and delete guards. A verdict is stored per binary hash. | Each launch requires the `systemPrompt.append` capability. After the first `initialize` reply of a version this host run has not checked, `antigravity.check_login_structure` (also `oc.sh neon_switch check`): the login file's key names, the enrolled account, the binary's program name. A verdict is stored per binary hash. |
| A red check | Refuses the upgrade unless `--force`; a red smoke warns | Printed and recorded in the verdict; it never refuses an install or a launch. A failed stdio proof selects pipes for that generation and raises one warning incident (`Host.warn_stdio`). A failed fork-notice proof leaves that fork's notice off: its source-alive name is not set. | Shown in `health.lifecycle.neon.login_check`, and in the verdict as the `login_shape` item. Separately, the start gate refuses a launch whose login account it cannot identify. |
| Rollback | `oc_upgrade.sh --rollback` (within a major, or `--binary` with a kept copy) | `claude_version.sh rollback`: freezes updates, repoints the launcher to a version marked good | `agy_version.sh rollback`: restores the newest kept copy (`mark-good` keeps two at most) |
| Updates by itself | No, as deployed: it moves only when `oc_upgrade.sh` runs | Only from the interactive UI, which the headless host never runs | Yes |
| The running version, as the harness sees it | `GET /api/info`, printed at each restart and compared only in the upgrade's smoke | `claude_code_version` in each `initialize` reply, kept as `native_cli_version` on the session record; `claude --version` in `host.subscription_preflight` | `agentInfo.version` at `initialize`, kept as `binary_version`; the binary's path and SHA-256 in each launch record, compared with nothing |
| Version watch | The Sunday timer | The Sunday timer | Recorded by the Sunday timer: the installed `sha12` and the last verdict |

`scripts/test_no_version_gates.py` fails any exact-version gate on an external tool, so every
safety here is a check or a rollback, never a pin. A verdict is keyed by the binary's SHA-256, not a
version string: `check-‹runtime›-‹sha12›.json` carries every check that ran, each with its own time,
mode and companion commit, and the names file beside it records the namespace literals for the next
artifact's comparison. `oc.sh native status` reads the installed binaries' verdicts, and
`oc.sh native review RUNTIME` writes one evidence packet for the names no entry covers.

Antigravity's default checks also include `native_check.delivery_literals`, using the
already-read binary bytes for the six exact strings declared `consumed` under
`surface.antigravity.delivery_literal` in `config/native_surface.toml`:
`The tool's output was truncated due to being too long. You can find the full output in a file at %s`,
`overwriteResult`, `injectSteps`, `userMessage`, `transcript_full.jsonl` and `<USER_REQUEST>`.
Each absent string becomes a named `delivery_literal` / `missing` verdict item through
`agy_version.sh check`, the engine minute check and the App's existing `🧬` warning.
This checks literal presence, not runtime behavior; it starts no `agy`, pins no version
and refuses no launch. A byte-identical binary with an older verdict needs one explicit
check after publication to populate the new check; future binary changes use the existing timer.

## 3. The native vocabulary the harness reads, and what an unknown does

| Runtime · kind | Where the harness enumerates it | An unknown |
|---|---|---|
| Claude · stream frame types | `host.KNOWN_TYPES`, read in `NativeSession.frame` | Kept as an `unknown_frame` event; the record gets `protocol_attention`; the register records `claude/frame_type/‹type›` (`holds_settlement`). |
| Claude · `system` subtypes | `host.SYSTEM_SUBTYPES` in `NativeSession.project` | An `unknown_system_subtype` event; the subtype joins the record's `unknown_system_subtypes`; the register records it (`refuses_collection`). `rules.collection_refusal` refuses that generation (`unknown_subtype`) only while the loaded inventory still rejects the subtype, so a review cures it at the collector's next pass, with no relaunch. |
| Claude · the hook the host registers, and the tools `system/init` lists | `host.INITIALIZE_HOOKS`'s matcher, built from surface `tool`; `NativeSession.project` at `system/init` | A renamed tool no longer reaches the root-search and delete guards (`root_search_witness` flags a call by one of the three names it knows that ran unseen). A tool name the inventory lacks is recorded (`claude/tool/‹name›`, `recorded`) and drives nothing. |
| Claude · environment names | The inventory's `env` entries, by `service_environment`, `child_environment` and `sanitize_environment` (§1.2) | Dropped from the child and recorded (`‹runtime›/env/‹name›`, `dropped`). The static checks report an embedded session-list name the inventory lacks (`session_lists`) and, in review, a namespaced literal new since the previous artifact. |
| Claude · settings and readback keys | Surfaces `profile_key`, `profile_env` and `readback_key`; `_REQUIRED_FALSE_PROFILE_KEYS`; the readback checks in `rules.collection_refusal` | An unreviewed profile key or profile env name marks the envelope (`unknown_profile_keys` / `unknown_env_names`) and is recorded (`profile_key` / `profile_env`, `recorded`). An effective-settings key the inventory lacks is recorded (`readback_key`). A missing or renamed key still refuses every generation (`setting_not_false:‹key›`, `no_env_block`, `cron_gate_open`, `state_events_off`). |
| Claude · control requests and launch flags | `controls.CONTROL_METHODS` and surface `cli_flag` (views) | Ours to change. A flag the installed binary no longer has is a `missing` item of its verdict (`native_check.cli_flags`), never a refusal. |
| Antigravity · ACP methods and capabilities | `antigravity.KNOWN_ACP_METHODS` in `Native.project` | A missing `systemPrompt.append` capability fails the setup. A method the inventory lacks is recorded (`antigravity/acp_method/‹method›`, `recorded`) and drives nothing. |
| Antigravity · `sessionUpdate` kinds | Surface `session_update` | Any other kind changes nothing; the register records it (`antigravity/session_update/‹kind›`, `recorded`, after the `session/load` replay return). The raw frame stays in the run folder. |
| Antigravity · hook events | `antigravity.HOOK_EVENTS`, a view of surface `hook_event` | An event outside the six is never registered, so it never arrives; a hook post naming one is refused and recorded (`antigravity/hook_event/‹event›`, `refused`). |
| Antigravity · transcript step types and statuses | `agy_context.KNOWN_STEP_TYPES` / `KNOWN_STEP_STATUSES` / `KNOWN_TERMINAL_STATUSES` (views of surfaces `step_type` and `step_status`), read in the live `Transcript.observe` | A type the inventory lacks is normalized, kept, recorded (`antigravity/step_type/‹type›`) and drives nothing. `KNOWN_TERMINAL_STATUSES` (`DONE`/`ERROR`/`INVALID`/`CANCELED`) is admitted across every step type without fabricating `DONE`; occupancy, `context_epoch` and delivery consumption still require `DONE`. An unknown status persists as `unrecognized_step` (`prefix_ok=True`, `continuity_lost=False`) and registers `effect='observation_blocked'` on BOTH the live `Transcript.observe` path and the observer-first `Runtime.apply_frame` path (`ObservedTranscript.native_register is None`). The observer's shadow transcript and `context_report` carry no register and write nothing. |
| Antigravity · environment names | The inventory's `env` entries and `AGY_`/`ANTIGRAVITY_` prefixes, read by `service_env.child_environment` | Dropped from the child and recorded (`‹runtime›/env/‹name›`, `dropped`); the static check reports a new `AGY_` or `ANTIGRAVITY_` literal the inventory lacks. |
| OpenCode · API and plugin contract | `oc_upgrade_checks.py`'s rows | A failed row at upgrade time. |
| OpenCode · shell markers | The inventory's `env` entries | Declared names are dropped from a child; the advisory `UP-19` prints a candidate's own new shell env name and never fails the upgrade. |

Every vocabulary in this table is a surface of the one reviewed file, read by the launch, the stream
readers, the collector, the update checks and the reading; the checks read it and never edit it. Each
module keeps its constant name as a view computed at import, so a reader's text stays true and the
literal list lives in one place only (NP4).

W1-F3's `session_card.prompt_drift_of(card)` is runtime-neutral: it normalizes a comma-separated string or a
list into the ordered, deduplicated markers, and `oc_claude.info`, `oc_agy.info`, `oc_managers`,
`oc_engage` and the App all render the same neutral DOCTRINE DRIFT line from `card/1` /
`Room._session_data`. It never enters `faults`, `phase`, `lifecycle_state`, `may_send` or `may_close`.

## 4. Where an unknown surfaces

```mermaid
flowchart TB
    U1["An unreviewed settings key or feature-gate env name<br/>in a launch envelope"]
    U2["An unknown system subtype;<br/>a missing or renamed readback key"]
    U3["An unknown frame type"]
    U4["An unknown Antigravity sessionUpdate kind, ACP method or step type;<br/>an inherited name outside the inventory"]
    U5["A new runtime version"]

    U1 --> I1["Collector: each name is claimed once host-wide (meta lifecycle.envelope_unreviewed_raised)<br/>and gets one item, envelope_unreviewed:‹name›, on the session record being judged then.<br/>Collection goes on."]
    U2 --> I2["Collector: a collection_refused:‹code› item on every affected session.<br/>That generation is never collected automatically."]
    U3 --> E3["An event and protocol_attention on that session's record"]
    U4 --> N4["The host's native-surface register (health.native_surface),<br/>served by oc.sh native status: one item per key,<br/>and one overflow item while the register is full"]
    U5 --> V5["Recorded on each session's record.<br/>Antigravity only: one login-structure check per new version"]

    I1 --> WQ["card/1 items → the engine's watch queue (engine/seats/watch.py)"]
    I2 --> WQ
    WQ -->|"envelope_unreviewed: default todo, once, no term"| TODO["A to-do in the queue. No message."]
    WQ -->|"collection_refused: close the session, or tell its owner"| BATCH["The owner is told, or the session is closed.<br/>A card for Dan, and the 24-hour rule, go to the inbox's 15-minute batch"]
    I2 --> HL["health.lifecycle: past_grace, causes_open"]

    CHECK["Engine minute check, claude-host row (oc_engine.answer), one live inventory.<br/>Leaks: unowned processes, eligible sessions overdue for collection, and<br/>ineligible sessions settled past their threshold with no blocker,<br/>named with their top two collection_refusal reasons"]
    I2 -->|"each row's collection_refusal"| CHECK
    HL -.->|"not read"| CHECK
    CHECK -->|"at CLAUDE_PROCESS_EXCESS leaks, and again at each further step"| SEND["oc_engine.send → oc_steer.run_manager under the Engine check label<br/>config/delivery.toml: at once, straight to the primary Manager"]

    BAR["Manager App title bar: compact amber items beside the pane toggles,<br/>each expanding into an overlay (/m: rows in the phone warning strip)<br/>all three mounted by titlebar-item.js: 💾 backup-warning.js over GET /api/backup/status ·<br/>↻ page-source.js over stamped meta tags · 🧬 native-warning.js over GET /api/native/status"]
    WQ -.->|"no path"| BAR
    SEND -.->|"no path"| BAR
```

- **The launch envelope and collection** are drawn in `opc-claude-host-sessions.md` (*Collection*).
  `rules.collection_refusal` no longer refuses for an unreviewed name: `collector_envelope` still
  marks the launch, `rules.unreviewed_envelope_names` re-judges the stored envelope against
  today's lists each time the collector judges that record (it returns before this step for an
  absent or closing process), and a name still unreviewed is claimed once host-wide in `meta` and
  given one item, on the session record being judged then. The claim and the item are two
  records: a forget removes that session's tables, not `meta`, and a claimed name is not raised
  again. What the watch queue still shows after that is not traced here.
- **The host's register** (`claude_headless/native_register.py`) holds one record per
  `‹runtime›/‹surface›/‹name›` the inventory does not know, at most 256, the one seen longest ago
  evicted and counted. A site records a name inside the transaction that commits the event carrying
  it, so the store never holds the event without its record; a record whose transaction rolled back
  is written at the next lifecycle tick. `health.native_surface` serves it from memory, and
  `oc_native.reading` turns it into one `unknown` item per key — with "reviewed; takes effect at the
  host's next warm restart" when the inventory already knows a name whose blocking effect waits on
  that restart — and one `overflow:host` item while the register is full.
- **The watch queue** gives `envelope_unreviewed` the default `todo`, with no term
  (`watch.DEFAULTS`, `watch.NO_TERM`), so it is never reopened or escalated.
- **The minute check** is drawn in `opc-engine-check.md`. It runs from a systemd timer outside the
  host and the keeper, and its send goes at once to the primary Manager. Its Claude row reads one
  live inventory and counts as leaks the unowned processes, the eligible sessions overdue for
  collection, and the ineligible sessions that have settled past their threshold and one cadence
  with no settlement blocker, naming the top two `collection_refusal` reasons. So an unknown that
  refuses collection is counted once the sessions it holds have outstayed their grace, and told
  when the leaks reach `CLAUDE_PROCESS_EXCESS`. It reads no item, no `health.lifecycle` key and no
  version, and an unknown that refuses nothing never reaches it.
- **The delivery table** (`config/delivery.toml`, `engine/seats/policy.py`) sends a notice at once
  only for a sender in the closed list `NOTICE_SENDERS` that a row names. It is drawn in
  `opc-desk.md`.
- **The App's title bar** holds three items of one pattern, all mounted by the one
  `titlebar-item.js` (`OCTitleBarItem.mount`), drawn in `opc-backup.md`, `opc-runtime-code.md` and
  here: a compact amber button beside the pane toggles that expands its details in a fixed overlay
  and takes no vertical space. The third, `static/native-warning.js`, reads this leg's own
  `GET /api/native/status` (`native_status.py`: one `oc.sh native status --json` child through the
  newest published `scripts/oc.sh`, reused 45 s) and shows `🧬 Runtime compatibility needs review ▾`
  at the first good reading with an item, so an unknown reaches Dan in the App as well as the
  Manager on duty through the minute check. It informs and never acts: no button, link or form of
  its own, and nothing is refused for it. The other two read neither the host's items nor this
  route.
