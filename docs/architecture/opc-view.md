# View requests and refresh observation

**Companion topics:** `opc-view`, retaining `opc-pane`.
**External NEXUS topics:** `nexus--broker`, `ra-carto-jobs`, `ra-workflowy-cache`.
**CLI `oc.sh view` / NOW / boom readers:** this document covers the desktop/`/m` NEXUS View render controller and refresh-activity observer; CLI session, program, NOW, running, and boom reader architecture (Room-backed across Claude, OpenCode, and Neon) lives in [opc-addressing.md](opc-addressing.md).

Desktop and `/m` retain one render controller and held document. One pending
View observer now reads refresh evidence independently of MCP initialization.
This is observation, not a page-delivery signal or a cache owner.

## Request and status paths

```mermaid
flowchart TB
    subgraph Browser["Desktop and /m: assets pinned to companion C and renderer N"]
        Hosts["Existing pane / sheet / phone adapters<br/>handle, origin and current shown state"]
        View["glimpse.js render<br/>same sequence fence and held document"]
        Watch["watchPendingRefresh<br/>one current pending visible render<br/>one independent status GET in flight"]
        Present["showStatus + g-refresh-status<br/>normal, Maximized and cold first open<br/>reported activity, old or unavailable"]
        Tokens["Tokens and Running gauges<br/>dynamic lane keys from the server payload;<br/>no title-based standing-role guesses"]
        Hosts --> View
        Hosts -->|"shown true or false; late load reads current host state"| Watch
        View -->|"start alongside POST; stop on settlement or obsolescence"| Watch
        Watch --> Present
    end
    subgraph App["App request threads from published companion C; existing origin guard"]
        RenderRoute["Existing render route<br/>request-local MCP handshake and tools/call"]
        StatusRoute["GET /api/glimpse/refresh-activity<br/>GlimpseClient.read_refresh_activity<br/>server-only token; no MCP initialization"]
        TokenRoute["POST /api/tokens: pane_tokens<br/>ledger-known lanes, birth accounting_owner,<br/>lane shape and standing_roles + lane_title"]
    end
    subgraph Daemon["Installed NEXUS execution domain D"]
        RenderTool["MCP initialize, initialized and render<br/>may be occupied"]
        Authorities["Actual Cartographer tasks and matching controls<br/>cache coordinator and final responsibility"]
        Sample["_refresh_activity_snapshot<br/>three facts on the owning loop; no content"]
        Pub["RefreshActivityPublisher<br/>connection-owned, coalesced latest value<br/>existing watcher pulse; no work awaits it"]
        Authorities --> Sample --> Pub
    end
    subgraph Broker["Separate installed broker B; existing authenticated listener"]
        Obs["RefreshActivityObservation<br/>current primary registration and instance<br/>increasing sequence; original observation clocks"]
        Read["GET /_nexus/refresh-activity<br/>recent / old / unavailable<br/>local observation only; no election or callback"]
        Obs --> Read
    end
    View -->|"same POST /api/glimpse/render"| RenderRoute --> RenderTool
    RenderTool -->|"ordinary completed render response"| View
    Watch --> StatusRoute --> Read
    Read -->|"qualified observation only"| StatusRoute --> Watch
    Pub -->|"optional full sample on existing broker connection"| Obs
    Tokens --> TokenRoute --> Ledger["usage.sqlite read-only snapshot<br/>one accounting and lane projection shared with the CLI"]
```

No arrow runs from refresh completion to render completion. Catalog, metadata,
ancestors and writer reads remain independent requests; View's writer attribution
(`view_writer.py`) reads read-only `Room` (`socket`/`tenures`/`program`/`sessions`/
`session`/`turns` via `pane_room.py`, with explicit `copy_unavailable` disclosure and
read-only Antigravity live turn descriptors), while Claude glance and `/api/claude/turns`
Room fallbacks live in [opc-programs.md](opc-programs.md) and
[opc-host-callers.md](opc-host-callers.md). View Refresh repeats
the existing render; it never starts map or cache refresh work.

## Observation contract

NEXUS publishes only actual non-done `CARTO_REFRESH` tasks with their matching
controls, the existing `idle` / `queued` / `running` coordinator phase, and
`_carto_has_final_responsibility()`. Terminal map status does not erase final
cache responsibility. No history file, PID, log message or inventory count
substitutes for those current authorities. Coherent transition marks set one
dirty indication without awaiting I/O; the existing watcher tick pulses it.
The publisher actually needs the daemon loop to run and send a sample.

The authenticated current primary's hello binds its existing daemon instance.
`refresh_activity/1` in the acknowledgement enables publication; an older
broker or producer disables observation only. The broker consumes samples
before generic routing and never broadcasts them. Exact-registration retirement
and increasing sequence admission prevent old sockets or late teardown from
renewing or erasing replacement evidence. HTTP reads do not elect a primary.

The five-second window labels reported evidence, not instantaneous liveness.
Original `observedAt` and `receivedAt` are preserved. Broker age includes
same-host UTC delivery time and the larger wall/monotonic residence interval.
The App and browser each add their entire local request-to-adoption interval;
invalid or backward intervals mean unavailable. This conservative bound can
over-age data, never renew it. Only `watchPendingRefresh` keeps a maximum across
reads of the same current render, broker, producer and sequence. The App retains
no cross-request status, sampler or persistent projection.

An accepted active sample remains independently readable during a later daemon
loop/GIL stall. A stall before publication yields unavailable or older evidence.
Neither activity nor its eventual completion establishes the cause of every
wait or delivery of this particular page.

The NEXUS wire and activation reference is `docs/REFRESH-ACTIVITY.md` in that
repository. The producer/broker source checkpoint for this build is
`f7d292f32be3f631b070b716cab2ee07cbc88d1e`; source identity is not activation.

## One presenter and lifecycle

`showStatus` alone paints the dedicated refresh line. Recent map, queued cache,
running cache and final pending work have distinct wording. Recent quiet facts
retire the explanation without settling the render. Old positive evidence is
dated and qualified as historical; unavailable is never idle. Pulses with the
same meaning do not rewrite the line, document, focus or held snapshot.

The observer starts alongside the POST and has no render abort capability.
Settlement or a newer choice stops its timers and aborts only its status GET.
Render token, owner identity, visibility epoch and request serial fence every
completion; observation revision separately fences expiry so an old timer cannot
overwrite a new sample, even while another status GET waits.

Host hide, document hide, freeze and resume revoke outstanding callbacks.
Retained positives stay dated historical evidence until a post-resume read
qualifies; showing never resets their clocks or per-sample maximum. Pagehide,
report navigation and `restorePoint` retire the departed watcher; restore also
invalidates the old render sequence without another request. Late host loads
notify only current visibility, never a captured render or shown state.

`glimpse.css` keeps the dedicated line visible in normal and Maximized View.
A cold first open has no held document, so remembered maximize is not yet
effective, but the same status line remains visible. Held content, source,
find, copy, history, composer and surrounding controls retain their owners.

## Source inventory and loading

| File | Consequential owners |
| --- | --- |
| `transcription-pane/glimpse_client.py` | `GlimpseClient`, `call`, `_rpc`, `read_refresh_activity`; boundary validation and response-local age helpers |
| `transcription-pane/view_writer.py` | `resolve_writer`, `WriterSources` (`seats`, `candidate`, `managers`, `writing`, `turn`); read-only `Room` ownership and `Room.turns` drains via `pane_room.py` |
| `transcription-pane/server.py` | `Handler._glimpse_route`; `main` retains published-source startup |
| `transcription-pane/static/glimpse.js` | `render`, `watchPendingRefresh`, `showStatus`, `shown`, `restorePoint`, `glimpseStart`; existing catalog, handle and maximize owners |
| `transcription-pane/static/sessions.js` | `viewChanged`, `showPane`, `openView` |
| `transcription-pane/static/app.js` | `desktopOpenInView`, `closeViewSheet` |
| `transcription-pane/static/m.js` | `phoneOpenInView`, `showPhoneView` |
| NEXUS `refresh_activity.py` | `RefreshActivityPublisher`, `RefreshActivityObservation` |
| NEXUS `server.py` | `_refresh_activity_snapshot`, existing task/coordinator marks and `connect_to_broker` |
| NEXUS `broker.py` | exact primary registry owners, `_handle_connection`, `run_broker`, `_refresh_activity_http` |

Published companion C, published renderer N, installed daemon D and resident
broker B are distinct loading identities. Preserve commit-addressed assets and
startup attestation described in [opc-runtime-code.md](opc-runtime-code.md).
Source integration and push belong to the Conductor. Later activation needs
the guarded App restart, browser reloads and attended daemon **and broker**
loading. Warm daemon restart alone reuses the broker. Capability is not Git
attestation or proof that the existing Windows binding is reachable from WSL.

Targeted Python, Node and actual-markup fixtures exercise inert transports,
held initialization/render paths, age, identity, lifecycle and geometry.
They are not production latency measurements, service activation or physical
iPhone/WebKit acceptance. Cache construction, publication/CAS, journal replay,
write guards, admission and final responsibility are unchanged.
