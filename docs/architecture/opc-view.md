# View requests and refresh-status ownership

**Companion beacon tag:** `opc-view`, a focused subset of `opc-pane`.
**External producer tags:** NEXUS `ra-carto-jobs` and `ra-logging`, restricted to
the named status owners below.

This is the existing architecture, not a proposed status implementation.
Desktop and `/m` share one View controller. It reports its own pending render,
but it does not currently read Cartographer job status.

## Source identity

- Companion behavior baseline: `8a230fbf2533a47fe2c31811e2ae5cf83c4541de`.
  The associated curation changes beacon comments and labels only.
- External NEXUS source baseline: `1ef4fbd5d3bf5835637f6b4e7e68b018ec9023d7`,
  in `workflowy-nexus-mcp-tools`. No NEXUS source is changed here.
- These are source identities, not claims about the serving App process,
  installed daemon package, selected renderer checkout or loaded browser assets.
  Those loading boundaries are documented in [opc-runtime-code.md](opc-runtime-code.md).

## One View request

```mermaid
flowchart TB
    subgraph Browser["Browser: separate hosts, one View page"]
        Editor["Desktop editor<br/>app.js: desktopOpenInView"]
        Pane["Desktop conversation page<br/>sessions.js: openView / showPane"]
        Sheet["Desktop OpenCode-mode sheet<br/>desktop-view-frame"]
        Phone["Phone /m<br/>m.js: phoneOpenInView / showPhoneView"]
        Page["Same glimpse.html + glimpse.js<br/>openHandle / renderEntry / choose"]
        Render["render<br/>increment state.seq; set busy<br/>show Rendering; await fetch"]
        Status["showStatus + note<br/>held document, errors and reply notices<br/>no refresh-job observation"]
        Catalog["readCatalog<br/>separate startup fetch; not a render prerequisite"]
        Editor -->|"Claude mode"| Pane
        Editor -->|"OpenCode mode"| Sheet
        Pane --> Page
        Sheet --> Page
        Phone --> Page
        Page --> Render
        Page --> Catalog
        Render --> Status
    end

    subgraph App["App process: ThreadingHTTPServer"]
        Route["Handler._glimpse_route<br/>origin and request validation"]
        Select["Finite render dispatch<br/>parcel: glimpse.run<br/>explicit Dock: anchor.dock.render<br/>estate: glimpse.estate"]
        Inventory["Catalog branch<br/>slice_group.list then anchor.dock.list"]
        Client["Request-local GlimpseClient<br/>call / _initialize / _rpc"]
        Route -->|"render"| Select --> Client
        Route -->|"catalog"| Inventory --> Client
    end

    subgraph Daemon["NEXUS daemon: one serving event loop"]
        Init["MCP initialize"]
        Notify["MCP notifications/initialized"]
        Tool["MCP tools/call<br/>requested render or inventory tool"]
        Init -->|"reply awaited"| Notify
        Notify -->|"HTTP response awaited"| Tool
    end

    Render -->|"POST /api/glimpse/render"| Route
    Client --> Init
    Tool -->|"render: Markdown or row envelope<br/>catalog: inventory data"| Client
    Client -->|"completed render response"| Render
    Client -->|"completed catalog response"| Catalog
    Render -->|"only the current sequence adopts<br/>Markdown, rows, spec and notices"| Status
    Catalog -->|"GET /api/glimpse/catalog<br/>two serial tools/call requests in its own client"| Route
```

- The normal handle entry becomes a parcel with `value: {node: handle}` and
  `options.include_rows: true`. The browser does not await the catalog before
  starting that request. A note recognized as a named estate can cause a later
  estate render through the same controller.
- Each render route constructs its own client. That client serially awaits
  initialize, the initialized notification's HTTP response and the tool call.
  `_rpc` uses a 30-second socket timeout, not one whole-route deadline. A lost
  MCP session permits one reinitialization/replay; explicit cache refresh is
  never replayed. The separate typed `include_rows` compatibility fallback
  retries only that refused option on the same request-local client.
- `render` rejects an older sequence's success or failure. It retains the last
  document while waiting and on failure; a failure labels it last successful.
  There is no refresh-job fetch, timer or job-state field in this controller.
- `#g-status` is the shared inline status region. `note` currently writes
  `Rendering …` there. Maximized View hides ordinary status lines, including
  that render note; errors and writer notes remain eligible to show. This
  visibility is owned by `glimpse.css`, not by desktop and phone copies.
- The browser fetch is asynchronous and the App uses per-request threads.
  A waiting render is not a modal lock on the surrounding composer or tabs.
  This is a source-level separation, not a measured responsiveness guarantee.
- Catalog, optional root metadata, ancestors and writer lookup are separate
  requests. Render notices arrive with the completed render response; they
  cannot explain a wait before that response. View's Refresh repeats the render;
  it never launches a map refresh or the explicit cache-refresh route.

## Existing refresh-job status

The following owners are in the separate NEXUS repository. A Cartographer map
refresh job and its later nodes-export cache refresh are different lifetimes.

```mermaid
flowchart TB
    Launch["_start_carto_refresh_job<br/>launch_carto_refresh_job"]
    Task["_schedule_carto_job / _run_carto_job<br/>actual daemon task and CartoJobControl"]
    Live["_carto_live_job_projection<br/>pending admission, current control<br/>or retained terminal proof"]
    Writer["CartoJobRecord / merge_write_carto_job_status<br/>joined head writes; atomic replacement"]
    Disk["Configured cartographer_jobs directory<br/>job JSON heads and separate evidence"]
    Final["_finalize_carto_task<br/>terminal status attempt; claim finalization<br/>terminal proof and final-delivery handoff"]
    Debt["_record_carto_task_terminal<br/>relevant final cache responsibility"]
    Cache["_refresh_carto_job_tracker_once<br/>existing nodes-export refresh coordinator<br/>adopted receipt, policy skip or pending retry"]
    Scan["_scan_carto_job_files_async<br/>capture live projection on the loop<br/>join head scan off the loop"]
    MCP["_system_job_status_impl<br/>compact inventory or one-job summary/detail"]
    Widget["_handle_carto_list_jobs<br/>same scan; legacy or generation-aware reply"]
    Reader["Existing readers<br/>MCP clients and companion oc_map_refresh<br/>Workflowy extension Jobs drawer"]
    Broker["Separate broker process<br/>routes widget polls to the daemon<br/>does not produce job truth"]

    Launch --> Task
    Task --> Live
    Task --> Writer --> Disk
    Task --> Final
    Final --> Writer
    Final --> Debt --> Cache
    Debt -->|"retained terminal proof"| Live
    Live --> Scan
    Disk --> Scan
    Scan --> MCP --> Reader
    Scan --> Widget --> Broker --> Reader
    Reader -->|"widget poll routed through broker"| Broker
    Broker -->|"carto_list_jobs handled on the daemon loop"| Widget
```

- Task/control and final proof own current execution truth. Disk job rows are
  presentation/history, not ownership or liveness authority. Scanning without
  a live overlay classifies a nonterminal row as abandoned. Startup also marks
  old nonterminal jobs failed with `daemon_restarted`; a failed status write can
  leave disk behind the loop's retained proof.
- The normal live presentation is preparing/waiting/running, or cancelling
  after a stop request. The shared terminal vocabulary is `completed`,
  `completed_with_warnings`, `failed` and `cancelled`. Unknown or blank values
  count as active for the existing history-retention predicate; that is not
  positive evidence that an unknown job is executing.
- `updated_at` is a job-write clock, not an independent observation clock or a
  periodic liveness promise. Current daemon-task jobs have no heartbeat writer;
  the legacy response key is null. A recent file timestamp alone does not prove
  that its task is still running.
- `system.job.status` defaults to active rows, with bounded newest-first lists,
  `matched`, `returned`, `omitted` and `truncated`. Its total active count covers
  the entire inventory, not just a requested kind. The legacy `detached_jobs`
  result key does not imply a detached worker: current task execution uses
  `daemon_task`, and the compact rows carry `detached: false`.
- A job can report terminal status before its final nodes-export refresh has
  completed. Relevant terminal proof creates a separate pending/reserved final
  responsibility; the existing coordinator later supplies an adopted receipt
  or the configured policy skip, otherwise responsibility remains pending.
  Terminal job status proves neither cache adoption nor delivery of a waiting
  View request.

## Independence and the current missing connection

Both public job-status paths must first run on the same daemon event loop that
serves MCP initialize, initialized and render. Their head scans and formatting
are offloaded, but scheduling them and returning their results still need that
loop. A second MCP call or a widget poll is therefore not an independently
responsive status channel during an event-loop stall.

The job files can be read without the render RPC, but they omit the live
projection that corrects disk history. The App currently has no job-file reader,
job-status route or View subscription to either public job-status path. No
independent fresh-current status contract is established by these existing
owners. This baseline does not choose an extension or a new transport.

Slow requests do not themselves prove refresh activity or its exclusive
causation. Freshness, unavailable observations, daemon replacement, final cache
work and the waiting render's own completion remain distinct facts.

## Focused source inventory

`opc-view` curates these companion entry points and consequential owners;
unlisted thin helpers remain reachable through their callers.

| Path under this repository | Symbols |
| --- | --- |
| `transcription-pane/server.py` | `main`, `Handler._glimpse_route` |
| `transcription-pane/glimpse_client.py` | `GlimpseClient`, `GlimpseClient.call`, `GlimpseClient._rpc` |
| `transcription-pane/static/glimpse.js` | `render`, `showStatus`, `readCatalog`, `openHandle`, `toggleMaximized`, `glimpseStart` |
| `transcription-pane/static/app.js` | `desktopOpenInView` |
| `transcription-pane/static/sessions.js` | `showPane`, `openView` |
| `transcription-pane/static/m.js` | `phoneOpenInView`, `showPhoneView` |

External status trace, selected from NEXUS `ra-carto-jobs` and `ra-logging`:
`server._start_carto_refresh_job`, `_schedule_carto_job`, `_run_carto_job`,
`_finalize_carto_task`, `_record_carto_task_terminal`,
`_refresh_carto_job_tracker_once`, `_carto_live_job_projection`,
`_scan_carto_job_files_async`, `_scan_carto_job_inventory_locked`,
`_system_job_status_impl` and `_handle_carto_list_jobs`;
`carto_job_runtime.CartoJobControl`; `config.merge_write_carto_job_status` and
`CARTO_TERMINAL_STATUSES`; `carto_job_record.CartoJobRecord`; and
`job_status_view.summarize_job_inventory`. Companion
`scripts/oc_map_refresh.py::main` is an existing MCP status reader, not an App
status producer.

## Existing checks, not new acceptance

The relevant retained checks are `test_glimpse_client.py`,
`test_glimpse_routes.py` and `glimpse-view.test.cjs` under
`transcription-pane/tests/`, with actual-page fixtures documented in the
component README's Checks section. They cover transport/session handling,
guarded render envelopes, latest-choice ownership, retained documents and
shared desktop/phone hosting. They do not establish an independent refresh
status feature or its live responsiveness. This baseline runs no project tests
and claims no serving deployment, performance result or activation.
