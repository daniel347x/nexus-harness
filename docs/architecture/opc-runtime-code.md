# How landed code reaches running processes

**Beacon tag:** `opc-runtime-code`

**Scope:** Git landing routes, checkout-based launchers, installed OpenCode files,
and the separate NEXUS deployment. This is the current architecture, not a proposed
deployment design.

The remote branch, the primary checkout, installed files, and code already in a
process are four different things. Nothing currently makes a companion restart
update the checkout from the remote branch.

```mermaid
flowchart TB
    subgraph Git["Git: publication and the local checkout are separate operations"]
        W["Feature or integration worktree<br/>its own branch and working files"]
        P["Primary checkout<br/>local main and its working files"]
        R["GitHub companion refs/heads/main"]
        T["Local origin/main<br/>a remote-tracking ref, not a checkout"]
        W -->|"primary-first: merge or fast-forward"| P
        P -->|"then push"| R
        W -->|"remote-first: push HEAD:main"| R
        R -->|"fetch; a successful push also updates tracking"| T
        T -->|"separate merge or pull in the primary"| P
    end

    C["Source checkout of the invoked script<br/>configured live paths use the primary"]
    P --> C
    W -.->|"invoking a worktree's launcher can use that worktree instead"| C

    subgraph Companion["Companion code loading: no fetch or origin/main comparison"]
        Q["oc.sh claude_restart<br/>detached queue worker"]
        H["claude_restart.sh<br/>RestartLifecycle → start_host_fresh<br/>claude_host.py start → serve"]
        HP["Claude host Python modules<br/>retained in memory until host replacement"]
        N["Native Claude and Antigravity sessions<br/>their own binaries, prompts and launch snapshots"]
        A["Manager App start.sh restart<br/>server.py and imported Python modules"]
        B["Browser assets<br/>read from disk on requests; loaded into the page"]
        I["restart_oc_server.sh<br/>opencode_server: probe then install"]
        F["Installed OpenCode files<br/>~/.config/opencode plus ~/AGENTS.md"]
        O["OpenCode service<br/>plugins and agents hot-load<br/>config reload and process replacement are distinct"]
        X["Payload proxy restart<br/>new Python accepts; old Python drains admitted calls"]
        E["oc.sh engine run<br/>keeper and imported modules stay resident"]
        J["System and user timer jobs<br/>fresh oc.sh / Python on each invocation"]
        S["Other resident helpers<br/>phone-links and the memory-cap watcher"]
        K["Installed tripwire copy<br/>/usr/local/lib/oc-tripwire"]

        Q --> H
        H --> HP
        HP -->|"fresh launches read current repository files"| N
        HP -.->|"warm adoption preserves native processes and snapshots"| N
        A -->|"static file requests"| B
        I --> F
        F --> O
    end

    C --> Q
    C --> H
    C --> A
    C --> I
    C --> X
    C --> E
    C --> J
    C --> S
    C -->|"tripwire install copies the script"| K
    U["Separately installed upstream OpenCode binary<br/>~/.opencode/bin/opencode"] --> O

    subgraph Nexus["NEXUS: a selected installed commit, not the source checkout"]
        NR["GitHub NEXUS refs/heads/main"]
        NC["NEXUS source checkout"]
        D["deploy / full commit SHA / venv<br/>installed package and frozen dependencies"]
        SEL["selected.json"]
        ND["Windows NEXUS daemon<br/>reports its installed package_commit"]
        NR -->|"default Restart or Update resolves main once and installs that SHA"| D
        D -->|"select installation"| SEL
        SEL -->|"Start, or Restart after drain and process exit"| ND
        NC -.->|"supplies the PowerShell launch scripts, not daemon package imports"| SEL
        NC -->|"App /nexus-md reads live renderer files"| B
    end
```

## Git landing has no single executable owner

- The quick-worker landing rule and the parallel-programs rule prescribe the
  **primary-first** route: update the job from current main, fast-forward the
  primary, then push. A full program hands integration to its Conductor; Git
  itself does not impose the same ordering on that integration.
- A worktree can instead push `HEAD:main` directly. That changes GitHub's main
  and usually the shared `origin/main` tracking ref, but neither local `main`
  nor the primary working files. The primary catches up only when someone
  separately merges or pulls there.
- Ordinary hand pushes, including pushes from another clone or GitHub-side
  merges, likewise do not update this machine's checkout. The local tracking
  ref can itself be stale until a fetch.
- No `oc.sh` command owns general integration of companion main.
  `oc.sh pocock --adopt` is a narrow exception for publication: on main it stages
  and commits its adopted skill files, then pushes `origin main`. Its local
  fast-forward is in the separate upstream skills clone, not companion main.
  The export, HTML and memory tools commit to **nexus-data**, whose repository has
  no remote; they do not publish companion main.

The `main` reflog records local reference changes, not remote push actors. A
`merge origin/main: Fast-forward` entry proves a local catch-up, not one particular
person, program or number of remote pushes.

## Loading interfaces and their sources

| Interface | Source selected today | When new bytes enter a process |
|---|---|---|
| `oc.sh claude_restart --warm` | `oc_claude_restart.py` locates `claude_restart.sh` beside itself; that wrapper imports its own `claude_headless.restart` | The restart module's `start_host_fresh` launches the sibling `claude_host.py`; the replacement imports that checkout's host code |
| The Neon program's activation helper | Its `activate.py` hard-codes the companion primary path and runs that path's `claude_restart.sh --warm` | Exactly the same host restart path; the helper does not fetch or move Git |
| `claude_host.sh start` | The `claude_host.py` beside the wrapper | Explicit host start; its Reader fork parent and later children inherit the code imported at that start |
| Native session launch | Host launch implementation plus repository persona, settings and prompt files; native binaries are separately installed | A fresh native process; warm host adoption keeps existing processes and stored snapshots |
| `transcription-pane/start.sh restart` | `server.py` beside the invoked wrapper, with sibling companion imports | Guarded pane process replacement; page assets are separate disk reads and browser loads |
| `restart_oc_server.sh --activate` | `opencode_server.REPO` is derived from the invoked Python file | Probe then copy to the installed config, plugins, agents and home instruction file; plugin and agent watchers load copies, and only changed config requests a reload |
| OpenCode warm or guarded restart | The same installer plus the separately installed OpenCode binary | Process replacement; warm mode leaves the payload proxy alone |
| `oc_payload_proxy.sh restart` | `oc_payload_proxy.py` beside the invoked wrapper and its sibling imports | Successor start; the predecessor retains its implementation while admitted calls drain |
| `oc.sh engine run` | `oc_engine.py` and `engine/` in the invoked launcher's checkout | Keeper start, with later first-use imports possible; a checkout update does not reload resident modules |
| Archive, backup, export, engine check and other timer jobs | Installed unit `ExecStart` paths point to the companion primary `scripts/oc.sh` | Each invocation starts a fresh interpreter from the checkout as it stands then |
| Phone-links and the memory-cap watcher | Checkout scripts and their imports | Their own service starts, not each timer tick elsewhere |
| The tripwire watcher | An installed Python copy; the Windows watcher is also copied on install | `tripwire install` refreshes the copies; service or task replacement loads them |
| NEXUS default restart | GitHub main resolved once to a full commit, installed under `deploy/<sha>/venv` | Install and select, drain, wait for old process exit, then start and verify the exact target commit |
| NEXUS `Start` or `-SameVersion` | The selected deployment, or the running installed version | No newest-main lookup; an explicit pinned revision also intentionally differs from latest main |

System units generally have no working-directory setting and start in `/`; user
units start in the user's home. That does not select the code: their absolute
`ExecStart` paths do. The NEXUS venv used by many WSL scripts supplies Python
dependencies; it does not install the companion modules those scripts import.

## What a version statement can honestly mean

The host and App expose process identity but no startup commit attestation.
Comparing a PID's start time with the primary's reflog identifies the checkout
reference at start, not the exact version of every resident or lazily imported
module. The proxy publishes a startup content hash for three source files;
OpenCode's installed files can be compared individually. Neither is a universal
companion commit identity. NEXUS does expose its installed full commit.

A checkout can be current while a resident process still uses earlier code.
Conversely, an old process can serve newer disk assets or load a module for the
first time after a merge. Warm handoffs deliberately retain already-running
work. These are separate from the avoidable fault where even a newly restarted
host imports a checkout behind the published main.

There is one maintained diagram for `opc-runtime-code`. The shell and PowerShell
entry points above are documented explicitly because this Cartographer map does
not expose them as Python or JavaScript AST symbols. The dynamic beacon slice
marks their Python loading owners and consequential installation interfaces,
not unrelated Git-writing tools.
