# Context measurements, target advice, and send-time refusal

**Beacon tags:** `opc-basic`, `opc-claude-seats`, `opc-neon-host`, `opc-host-callers`, `opc-proxy-plugins`, `opc-agents-prompts`, `opc-v2-reader`.
**Scope:** the context paths within these broader topics, not their whole slices.
**Source baseline:** `cc2934039db61c77cf824855e7895f40ef112655`.
**Status:** current source architecture, including competing decisions and unused catalog data. This is not a proposed repair or a claim about installed processes.

One profile file feeds readers with different rules. A recorded engine size, G7's
effective denominator, and a tool's advisory target are not interchangeable.

```mermaid
flowchart TB
    subgraph FACTS["Recorded facts and the separate OpenCode live measurement"]
        CL["Claude NativeSession._project_frame<br/>primary usage; result modelUsage with one entry<br/>contextWindow is the engine-reported size"]
        NE["Neon Native.stdout -> Native._project_frame<br/>ACP usage_update.used and usage_update.size<br/>ignore load replay; no profile cap here"]
        WRITE["sessions.record_output<br/>generation-fenced spool commit<br/>stores host-supplied tokens, window, timestamp"]
        BIRTH["F1 _record_f1_session_columns<br/>validated caller context_target at birth only<br/>resume does not replace it"]
        DB[("engine.sqlite3 sessions<br/>context_tokens · context_window · context_at<br/>context_target · model · role")]
        OC["Room.opencode_live_context<br/>completed assistant usage and executed model<br/>window from the exact session's current Location<br/>no stored context copy"]
        ROOM["Room.session<br/>recorded columns; live_context on OpenCode live reads<br/>stored OpenCode context_window remains NULL"]
        CL & NE --> WRITE --> DB
        BIRTH --> DB --> ROOM
        OC --> ROOM
    end

    subgraph POLICY["Shared declaration, different loaders and consumers"]
        JSON["config/context_profiles.json · context-profiles/1<br/>Neon: window 498303 · conductor 0.90<br/>handoff 0.90 · land_by 0.95"]
        STRICT["oc_claude.load_strict_context_profile<br/>read file per evaluation; exact case-insensitive ids<br/>skip fallback rows; no regex or variant stripping"]
        TSLOAD["companion-schema.loadContextProfiles -> loadSchema<br/>bound-root cached JSON and row validation"]
        MIRROR["context-status.ts CONTEXT_PROFILES<br/>module-load projection, not another policy file<br/>drops fallback rows; no window field"]
        RESOLVE["resolveProfile<br/>strip variant; exact full id, then bare id<br/>no regex or fallback row"]
        COMMON["oc_common.context_profiles -> context_profile<br/>read file each call; exact ids then regex/fallback<br/>profile_target has its own role and default rules<br/>not the G7 or plugin policy path"]
        JSON --> STRICT
        JSON --> TSLOAD --> MIRROR --> RESOLVE
        JSON --> COMMON
    end

    subgraph G7["Send-time G7: role composition and two refusal decisions"]
        EV["oc_claude.evaluate_context_guard<br/>OpenCode: tokens / live_context.window, no profile cap<br/>Claude and Neon: tokens / min(recorded, positive profile.window)<br/>compose handoff and land_by by role and context_target"]
        VERDICT["Reading: recorded context_window + effective_window<br/>fraction · handoff · land_by · crossed_line · state · reason<br/>fraction >= land_by: refuse; else >= handoff: warn; else ok<br/>missing required model, size or both lines: not_known<br/>raw profile window and profile name are not returned"]
        ENFORCE["oc_claude.enforce_context_guard / follow_up<br/>obeys state == refuse; SeatError context_target_crossed<br/>exit 3 unless --force; wording uses land_by<br/>warn and forced refuse print crossed_line"]
        ASKREAD["oc_ask.context_reading<br/>session path projects evaluator state and effective window<br/>explicit report path returns used/window/lines without state"]
        ASK["oc_ask.context_guard for direct-session ask and steer<br/>honors not_known, otherwise recomputes used / window<br/>independent fraction >= land_by refusal, not state == refuse<br/>Refused context_past_land_by, exit 4 unless --force-context"]
        ENG["oc_engage._guard_context_view<br/>past = evaluator state == refuse<br/>conductor_card / workers_of / moves_of<br/>close context-full ask/offer choices; no second threshold math"]
        ROOM --> EV
        STRICT --> EV --> VERDICT
        VERDICT --> ENFORCE
        VERDICT --> ASKREAD --> ASK
        VERDICT --> ENG
    end

    subgraph TOOLS["Model-visible context tools are not the send guard"]
        PLUGIN["OpenCode ContextStatusPlugin / setupContextStatus<br/>one oc.sh room session SID --json door<br/>live window on OpenCode, recorded window otherwise<br/>optional window_override; never profile.window<br/>target: threshold argument > context_target > role profile target<br/>LAND / HANDOFF advice, not a context refusal<br/>door and argument errors remain tool errors"]
        BOUND["agy_context_mcp.handle or claude_context_mcp.handle<br/>shared handle_message -> tool_result -> bound_call<br/>I-3 check_caller and Room.session(live=False)<br/>one read-only snapshot; no host socket"]
        RAW["Bound MCP text JSON and structuredContent<br/>id · engine · generation · model · role<br/>context_tokens · context_window · context_at<br/>state means measurement availability, not a G7 verdict<br/>no profile window, target lines or guard evaluation"]
        ROOM --> PLUGIN
        RESOLVE --> PLUGIN
        ROOM --> BOUND --> RAW
    end

    subgraph DISPLAYS["Recorded-size displays, not G7's effective denominator"]
        CLI["oc_agy.context_of -> context_line<br/>recorded tokens / window plus optional stamped target<br/>oc_room session text: separate stored and live_context lines"]
        META["manager-v2.reader.session_context -> session_meta<br/>window_tokens = sessions.context_window<br/>no planning_reference field; context_at absent means not recorded"]
        DESKTOP["v2-conversation-core.js paintContext<br/>prefers planning_reference.tokens if supplied<br/>current reader does not supply it, so uses window_tokens"]
        PHONE["transcription-pane/static/m.js<br/>context meters use window_tokens"]
        ROOM --> CLI & META
        META --> DESKTOP & PHONE
    end

    subgraph CATALOG["Separate carried catalog reference, not a live denominator"]
        MODELS["config/models.json antigravity.models.*.context_reference<br/>planning_reference 498303 · first_checkpoint 544628<br/>preparation_fraction 0.90 · strong_landing_fraction 0.95"]
        VALID["model_catalog validation requires context_reference"]
        ACCESS["neon_context_reference accessor<br/>no production caller"]
        PROJECTION["agent_catalog.native_quick_workers_projection<br/>copies context_reference -> oc_backend.native_quick_workers<br/>no production consumer of the projected key"]
        MODELS --> VALID
        VALID --> ACCESS & PROJECTION
    end
```

## G7's current role composition

Let `T` be a valid stamped `sessions.context_target`; profile fractions below
mean valid fractions in `(0, 1]`. A missing value remains unknown, not zero.

| Role | Warning line (`handoff`) | Refusal line (`land_by`) |
|---|---|---|
| `conductor` | `T`, else profile `conductor` | The same line as `handoff`, even when the profile has a different `land_by` |
| Worker roles | Profile `handoff` | `T`, else profile `land_by`; a stamp can lower this line |
| Every other role | `T`, else profile `handoff` | `max(T, profile.land_by)` when both exist; otherwise whichever exists |

Worker roles are `worker`, `helper`, `seat`, `base`, `relay-leg`,
`relay-auditor`, `desk-run`, `desk-explain`, `desk-grill`, `manager_fork` and
`conductor_fork`. Refusal is checked before warning. `not_known` does not
refuse; neither send adapter treats an unknown measurement as zero.
The two refusal comparisons currently agree on the session path because
`context_reading` passes through the evaluator's effective window and composed
lines. They are nevertheless two decisions; the report path need not carry a
verdict at all.

The plugin instead selects one advisory target: `conductor` for Conductors,
`land_by` for worker roles, and `handoff` for registered primary roles. A stored
target replaces that target outright. For handoff or land-by policy, a declared
token target takes precedence over the fraction and is divided by the tool's
window. None of the current profile rows declares a token target. An unknown
role or missing target is reported as unknown unless an explicit or stored
target supplies the fraction.

## What the different sizes mean today

For a Neon session reporting `1,048,576`, the bound tool and recorded-size
displays expose `1,048,576`; G7 divides by `498,303`. With no stamped target,
G7 refuses a Neon Conductor at `90%` and a worker at `95%` of that effective
window. Claude Conductors similarly collapse onto their profile's `70%`
Conductor line rather than its separate land-by fraction. These are current
refusals, not advice-only behavior.

`models.json` carries another reference but supplies neither the bound tool nor
G7 nor the current chip denominator. There is no `agy_context.py` production
consumer. The desktop chip's alternate denominator preference is latent, not a
live edge from that catalog.

Related views: [plugin wiring](opc-proxy-plugins.md) is the advisory plugin
view, [OpenCode sessions](opc-opencode-sessions.md) owns live measurement
details, [host callers](opc-host-callers.md) separates the bound Room read from
the native hook's host IPC, and [agents and prompts](opc-agents-prompts.md)
owns the catalog and prompt composition. This file is the context-module
replacement target; those broader views are not alternative policy definitions.
