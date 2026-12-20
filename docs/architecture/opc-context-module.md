# Context measurements, target advice, and send-time refusal

**Beacon tags:** `opc-basic`, `opc-claude-seats`, `opc-neon-host`, `opc-host-callers`, `opc-proxy-plugins`, `opc-agents-prompts`, `opc-v2-reader`.
**Scope:** context paths within these broader topics, not their whole slices.
**Contract:** [ap:ZXFCXC] rev 2. Source architecture, not installed-process proof.

A recorded engine size, the supported profile window, and G7's effective
denominator are separate facts. One profile file owns policy; one evaluation
composes the verdict; one formatter labels the sizes and the crossed line.

```mermaid
flowchart TB
  subgraph FACTS["Recorded facts, unchanged writers, and the separate OpenCode live measurement"]
    WRITE["sessions.record_output<br/>host-supplied size only"]
    BIRTH["F1 birth stamp<br/>context_target at start only"]
    DB[("sessions.context_window = engine size<br/>context_target = birth stamp")]
    OC["Room.opencode_live_context<br/>completed assistant usage and executed model<br/>window from the exact session's current Location<br/>no stored context copy"]
    ROOM["Room.session<br/>recorded columns; live_context on OpenCode live reads<br/>stored OpenCode context_window remains NULL"]
    WRITE --> DB
    BIRTH --> DB --> ROOM
    OC --> ROOM
  end
  subgraph POLICY["One profile file: one G7 lookup, separate helper and plugin loaders"]
    JSON["context_profiles.json context-profiles/1<br/>Neon window 500000 · refuse null<br/>handoff 0.9 · land_by 0.95 · conductor 0.9<br/>other rows: refuse = today's land_by"]
    STRICT["load_strict_context_profile<br/>exact ids, once per evaluation"]
    TSLOAD["companion-schema.loadContextProfiles -> loadSchema<br/>bound-root cached JSON and row validation<br/>refuse absent, null or in (0, 1]"]
    MIRROR["context-status.ts CONTEXT_PROFILES<br/>module-load projection, not another policy file<br/>drops fallback rows; no window or refuse field"]
    RESOLVE["resolveProfile<br/>strip variant; exact full id, then bare id<br/>no regex or fallback row"]
    COMMON["oc_common.context_profiles -> context_profile<br/>read file each call; validates refuse<br/>exact ids then regex/fallback<br/>profile_target has its own role and default rules<br/>not the G7 or plugin policy path"]
    JSON --> STRICT
    JSON --> TSLOAD --> MIRROR --> RESOLVE
    JSON --> COMMON
  end
  subgraph G7["One verdict"]
    EV["evaluate_context_guard<br/>OpenCode: live_context.window, no cap<br/>else min(recorded, profile_window)<br/>reading returns profile_window and profile_name<br/>refuse null: warn only, every role<br/>refuse number: today's role composition"]
    ASK["context_guard and enforce_context_guard<br/>obey state; no second land_by refusal"]
    ROOM --> EV
    STRICT --> EV --> ASK
  end
  subgraph TOOLS["Model-visible tool, not a second lookup"]
    BOUND["agy_context_mcp.handle or claude_context_mcp.handle<br/>shared handle_message -> tool_result -> bound_call<br/>I-3 check_caller and Room.session(live=False)<br/>one read-only snapshot: recorded facts plus context_target<br/>no host socket"]
    FMT["format_context_status<br/>calls evaluate_context_guard once<br/>reads the one reading; no profile call"]
    RAW["tool_result JSON<br/>context_window stays recorded<br/>state stays measurement ok/not_known<br/>adds supported window, guard_state,<br/>handoff, land_by, crossed_line, text"]
    ROOM --> BOUND --> RAW
    EV --> FMT -->|"tool_result calls it once"| RAW
  end
  subgraph DISPLAYS["Same formatter, no planning_reference"]
    CLI["oc_agy.info · oc_room stored line on non-OpenCode rows<br/>the one format_context_status sentence<br/>oc_room still prints live_context separately"]
    META["manager-v2.reader.session_context -> session_meta<br/>one format_context_status call<br/>window_tokens = effective_window<br/>recorded_window_tokens = recorded engine size"]
    DESKTOP["v2-conversation-core.js paintContext<br/>divides by window_tokens<br/>title labels a distinct recorded engine size"]
    PHONE["transcription-pane/static/m.js<br/>meters divide by window_tokens<br/>chip titles label a distinct recorded engine size"]
    ROOM --> CLI & META
    FMT --> CLI & META
    META --> DESKTOP & PHONE
  end
  subgraph ADVISORY["OpenCode advisory plugin, outside the refusal path"]
    PLUGIN["OpenCode ContextStatusPlugin / setupContextStatus<br/>one oc.sh room session SID --json door<br/>live window on OpenCode, recorded window otherwise<br/>optional window_override; never profile.window<br/>target: threshold argument > context_target > role profile target<br/>LAND / HANDOFF advice, not a refusal and not this formatter"]
    ROOM --> PLUGIN
    RESOLVE --> PLUGIN
  end
```

## G7 role composition

Let `T` be a valid stamped `sessions.context_target`. Strict lookup uses exact,
case-insensitive `ids` on non-fallback rows, never `match` or a default. The
optional `refuse` field is null, absent, or a number in `(0, 1]`; all three
profile loaders reject other values, including booleans.

When `refuse` is null or absent, every role is advisory and `refusal_line` is
null. The strong-landing line is checked before the handoff line.

| Role | Handoff advice | Strong landing (`land_by`) |
|---|---|---|
| `conductor` | `T`, else profile `conductor` | Profile `land_by`, not collapsed |
| Worker roles | Profile `handoff` | `T`, else profile `land_by` |
| Every other role | `T`, else profile `handoff` | Profile `land_by`, not raised by `T` |

When `refuse` is numeric, the existing refusal points remain:

| Role | Handoff | Refusal line |
|---|---|---|
| `conductor` | `T`, else profile `conductor` | The same line; conductor collapse remains |
| Worker roles | Profile `handoff` | `T`, else profile `refuse`; a stamp can lower it |
| Every other role | `T`, else profile `handoff` | `max(T, profile.refuse)` when both exist, otherwise whichever exists |

Worker roles remain `worker`, `helper`, `seat`, `base`, `relay-leg`,
`relay-auditor`, `desk-run`, `desk-explain`, `desk-grill`, `manager_fork` and
`conductor_fork`. Refusal is checked before handoff warning on numeric rows.
`not_known` never refuses. Ask, steer, enforcement and engagement obey this
verdict; report-form readings without `state` are not refusal inputs.

## Sizes and model-visible state

OpenCode's effective and supported windows are `live_context.window`, without
a profile cap. Its existing plugin remains a separate advisory surface.
For other engines, the effective window is `min(recorded, profile.window)`
when the profile declares a positive integer window. The reading carries raw
`profile_window` and `profile_name`, even when the recorded window is smaller.
The formatter never reconstructs the profile window from that minimum.

The bound native tool reads recorded Room facts and `context_target` in one
attested snapshot. `tool_result` calls the formatter once, preserves measurement
`state` and recorded `context_window`, and adds labelled policy fields and
`guard_state`. A Neon conductor sees advice at 90% (450,000 tokens) and strong
landing at 95% (475,000 tokens) of the supported 500,000 window, never a hard
context refusal. A numeric-row Claude conductor still refuses at its conductor
fraction, not its separate profile `land_by`.

The CLI and App reader use the same formatter. App `window_tokens` is the
effective denominator; a distinct `recorded_window_tokens` is labelled
`recorded engine size` in both chip titles. There is no catalog window
authority or alternate chip denominator.

Related views: [plugin wiring](opc-proxy-plugins.md) covers the advisory plugin;
[OpenCode sessions](opc-opencode-sessions.md) owns live measurement;
[host callers](opc-host-callers.md) separates the bound Room tool from hook
host IPC; [agents and prompts](opc-agents-prompts.md) owns the remaining
model and prompt catalog. These are not alternative context-policy definitions.
