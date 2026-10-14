# Persistent Claude host — U03 transport foundation

This is a private local owner of the **official Linux Claude Code CLI**, not an inference proxy,
terminal driver, pane server or replacement OpenCode client. Claude handles subscription login,
inference, native tools/retries and transcripts. The host adds **no execution/control/initialize
deadline**. It neither purchases usage nor logs in, upgrades, retries a turn or silently sends
`continue`. Manager controls/supervision belong to U04, viewer/Send to U05/U06, seats to later units.

## Start explicitly, independently of the pane

From WSL (stdlib Python only):

```sh
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_host.sh start
printf '{}' | bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_host.sh call health
```

`start` detaches a new service and reports `start_requested`, **not readiness**; `health` verifies
the actual endpoint and returns the host PID/start witness. Duplicate hosts refuse; none is
implicitly reused or restarted. For foreground operation use `serve`. Reloading a browser, closing
a client or restarting the pane does not close CLI stdin. Nothing starts at boot or on history browsing.

Defaults:

* IPC: `/tmp/opencode/cc-<unix-uid>/host.sock` (private 0700 parent/0600 socket; same-UID peer check).
* State: `~/.local/state/opencode-companion/claude-headless/` (0700).
* Index/projections/receipts: `host.sqlite3`, FULL-synchronous WAL, private 0600.
* Native run: `<state>/<native-uuid>/g000001/`, then increasing generations on explicit resume.
  `stdout.bin`, `stderr.bin`, `stdin.bin` are append-only exact bytes; `launch.json` is secret-safe;
  `prompt.md`, `settings.json`, `mcp.json` are private immutable-per-run snapshots.
* `host.lock` plus `<uuid>/owner.lock`: exclusive `flock`; the native child inherits its UUID lock.
  Records include PID + Linux start ticks + boot ID. Restart reconciles witnesses/locks, exposes
  lost owners as `ownership_unknown`, and indexes retained but previously unindexed trailing bytes
  as `raw_reconciliation_gap`. It never automatically spawns another writer or replays an intent.

Operator-only test overrides: `--socket-path /short/private/host.sock --state-root /private/state`
go **before** `start`, `serve` or `call`. Use one canonical state root in normal operation. These
path/CWD/argv choices must not be exposed directly to a browser. Native transcripts remain under
Claude's normal `~/.claude/projects/`; `native_transcript_path_expected` is a prediction, not a verified
artifact or authority to send. Never pass `cc-UUID` through OpenCode's fuzzy `ses_` resolver.

## Exact local client contract (protocol version 1)

Python import: add the repository's `scripts/` to `sys.path`, then:

```python
from claude_headless.client import Client
client = Client()                         # default endpoint
result = client.call("state", execution_id="cc-<native-uuid>")
# In an asyncio pane/server: await client.acall("state", execution_id=...)
```

Each call opens one private Unix connection, sends an 8-byte unsigned big-endian byte length plus
UTF-8 JSON `{"method":...,"params":{...}}`, and receives the same framing with
`{"ok":true,"result":...}` or `{"ok":false,"error":...,"message":...}`. Explicit IPC limit: 64 MiB;
oversize is an error, never a cropped success. No client retries or timeouts. A lost Send response
means **query the same message receipt**, not allocate/repeat another semantic Send. CLI `call METHOD
--file /absolute/private/params.json` reads params from a UTF-8 file (stdin is also supported); avoid
placing private prompt/tool payloads on the shell command line. CLI output is private data too.

| Method | Exact params / result |
|---|---|
| `health` | `{}` → protocol version, host PID/start witness, paths, implemented/pending-unit capabilities. |
| `launch` | Required `native_uuid` (caller-preallocated canonical UUID), absolute `cwd`, explicit `model`, `effort`, `system_prompt` text. Optional `resume:false`, `role:"worker"` (`Manager`, `conductor`, `worker`, `helper`, `base`), `agent`, `program`, `socket_handle`, `parent`, operator `workflowy_url`. Returns registered `execution_id:"cc-UUID"`, generation, launch/state/provenance record. Initialize is asynchronous: query `state`/`control_receipt`; no timed wait/abort. |
| `launch` with `resume:true` | Host-owned UUID only, old PID/start witness gone and lock acquired. Same CWD/model/effort/role, exact prompt and config snapshots required; provenance retained. Explicit resume, not automatic crash recovery. Unsettled old receipts remain pending/uncertain and block fresh ordinary Send. |
| `send` | `execution_id`, integer `generation`, caller-preallocated `mid` (canonical message UUID), exact `submitted` nonempty text, exact `original` text. Persists and reads back both texts/hashes before journaling stdin, then returns `accepted` receipt. Same ID/same texts returns the existing receipt without writing again; different text/original refuses. Wrong generation, uninitialized/unconfirmed Max, logging failure or another unsettled input refuses. No invisible input queue. |
| `receipt` | `execution_id`, `message_uuid` → exact durable receipt or null. `written`, `acknowledged`, `started`, `completed`, status and result records are separate. Native replay must have both matching UUID and **exact submitted content** to acknowledge. |
| `state`, `list` | `state`: `execution_id`; `list`: `{}`. Launch/current owner, role/provenance, requested and actual choices, auth evidence, PID/start witness, generation, pending IDs, MCP/native-init pointers and infrastructure/protocol flags. `ready` means **transport initialized/Max confirmed**, not proven idle descendants or task success. Actual effort is unknown until U04 verifies controls. |
| `control_receipt` | `execution_id`, `request_id` → pending/native initialize (or internal control) receipt; it stays pending without a reply. |
| `permission_receipt` | `execution_id`, `generation`, `request_id` → full original lexical request/input, all reason fields, allow decision and exact response. |
| `replay`, `subscribe` | Optional `execution_id`, opaque `cursor` (null starts at beginning), `limit` (1–500, default100). Bounded metadata page: `events`, next `cursor`, `has_more`, `gap:false`. `subscribe` waits for a nonempty page; client `async for page in client.subscribe(...)` pulls pages. Foreign/ahead cursors refuse visibly. Disconnect cancels only that reader. |
| `raw` | Event `cursor`, optional byte `start:0`, `length:1048576` (max4 MiB). Returns `base64`, `next_start`, `total`, `has_more`. Exact bytes, including malformed UTF-8/newline spelling. Read all slices to reconstruct a large frame. No caller-selected file paths. |
| `tool_snapshot` | `execution_id`, `generation`, `tool_use_id`, optional input `frame_cursor` for ambiguity. Returns scoped final input (`input_raw`, lexical JSON) and model-facing tool-result `block_raw` records paired by tool_use_id. Identity includes execution/generation/event UUID/provider message ID/block index/tool ID/cursor; repeated native event identities are deduplicated in the snapshot, not erased from raw logs. Missing/offload data is not fabricated. Partial stream projection belongs to U05. |
| `close_input` | `execution_id`, `generation`; explicit operator action, only without unsettled input. Queues close behind the single writer, records intent/EOF/exit. `input_close_queued` is not settlement; read `process_exit`/state and native task evidence. Never use this as a silence policy. |

`interrupt`, `set_model`, `apply_effort`, `get_settings` currently return explicit
`status:"unsupported", unit:"U04"`. U04 adds correlated control/effective-readback policy, incident
classification, background settlement, silence observation and crash recovery. No unsupported method
is advertised as applied. No native context/seat/pane integration is claimed in U03.

## Launch and permission policy

`scripts/claude_headless/launch.py::build_launch` returns fixed `argv`, sanitized private `env`,
secret-free `safe` record and maintained `profile`. It pins `/home/daniel347x/.local/bin/claude`;
stream-json both directions, verbose/replay/partial output, stdio permission host, **host/manual**,
`--setting-sources ""`, explicit model/effort/UUID or same-UUID resume, private settings/prompt files,
and strict explicit Workflowy MCP. No shell string, arbitrary extra flags, allow-list, bypass,
`dontAsk`, API fallback, turn/dollar/global wall-clock cap. Login is unchanged and must be native
`claude.ai` / `firstParty` / `max`; initialize must corroborate Claude Max before Send. Version is
read without upgrading. No credentials, email/account IDs or inherited env values enter launch logs.

The maintained `config/claude-headless-settings.json` materializes the scratch hour profile with
compaction/memory/fast-mode off, byte watchdog/body-idle off and parsed-event/API/MCP timers at one
hour. **Positive `CLAUDE_CODE_RETRY_WATCHDOG_MAX_WAIT_MS` is absent and inherited values are removed.**
`CLAUDE_CODE_RETRY_WATCHDOG=1` stays on; MaxRetries15 is not a promise every failure retries forever.
Sanitization also removes all `ANTHROPIC_*`, `CLAUDE_CODE_USE_*`, injected OAuth/helper/simple/bare/
fast-mode/provider/model-remap/alternate-config-dir settings and inherited turn/budget caps.
Native model, artifact, transport and managed-policy limits still exist.

Workflowy URL: explicit operator override → `WORKFLOWY_MCP_URL` → dynamic WSL default gateway,
port8766 `/mcp`. Userinfo/query/fragment endpoints refuse (no credential-in-URL launch log).
`mcp.json` contains `timeout:3600000` and literal `Bearer ${WORKFLOWY_MCP_BEARER}`, not OpenCode's
`{file:...}`. The bearer is read from the existing broker file or supplied environment and lives
only in the child environment; it is not extracted from subscription auth or stored in argv/config.

**ALLOW BY DEFAULT:** every native `can_use_tool` is immediately journaled and answered:

```json
{"type":"control_response","response":{"subtype":"success","request_id":"<same-id>","response":{"behavior":"allow","updatedInput":"<original input JSON value, not this placeholder>"}}}
```

The real `updatedInput` is the input's **original lexical JSON slice**, avoiding float/Unicode/
escape roundtrip changes. No `updatedPermissions` is ever emitted. The full input/request and all
optional fields (workingDir, safetyCheck, consent, matched rules, suggestions, etc.) remain private
in the raw frame/permission receipt. Missing reason is `unknown`. Duplicate request IDs receive
the cached exact decision/response (also across resume generations) with no second decision mutation;
changed duplicate content is flagged. An absent input member is logged/flagged and allowed without
an `updatedInput` override—no missing original is fabricated as null or an empty object. Initialize's
pending-permission redelivery uses the same broker. MCP elicitation,
user-dialog and unknown controls are retained/escalation-needed, **not blindly approved**; output
drains continue. Intrinsically allowed tools and managed/hard policies may resolve natively;
no allow-list does **not** prove every tool call asks. Native denials/tool errors remain receipts.

## Durability, feed and next-unit seams

One async writer owns stdin. Independent byte readers continuously drain both stdout and stderr,
even with zero subscribers. Complete stdout frames are indexed with sequence, generation, arrival
time and raw byte offsets; malformed/unknown frames remain visible and do not stop later approvals.
Frames up to64 MiB are parsed (33 MiB fixture proven); larger frames are disk-spooled **in full**
and visibly `unsupported_frame`, never a prefix mislabeled complete (65 MiB fixture proven).
EOF retains an unterminated tail. Stdin intent, pipe-write evidence, exact native echo, lifecycle,
results, EOF and exit are separate durable records. Native PID exit is published even if a descendant
still holds an output pipe: state/owner are `exited_draining`/`draining` and the UUID lock remains held
until both drains reach EOF, then owner becomes `gone`. No timer kills the descendant. The host does
not import an SDK's 1 MiB buffer
or 60-second control wait. Subscribers pull the committed index; no viewer is a blocking tee and
there is no bounded raw-record eviction. On disk/index failure, state reports `infrastructure_error`,
withholds new input/durable-acceptance claims and keeps draining where possible; lost bytes are
not called silence or retried. Raw records contain **full private tool inputs**; do not publish them.

U04 extends `NativeSession.project/control`, `Host.dispatch/launch` and persistent Store projections;
use the existing indexed raw/result/control evidence and same-UUID locks, not another supervisor.
Results retain input UUID(s), origin, result_index, text/errors/denials, generation and raw cursor.
Background-origin results do not complete the human input. Exit0 without a matching result becomes
`uncertain`; unknown ownership never authorizes a second writer. **A receipt is not task acceptance.**
U05 consumes `replay/subscribe/raw/tool_snapshot` and deliberately reconciles partial/final/history
identities; host diagnostics are not evidence of model-facing output. U06 must enforce exact
registered Manager role/UUID/current-generation server-side before any browser mutation.

To stop an owned fixture, explicitly `close_input`, verify native `owner:"gone"` and exit evidence,
then end that host using its verified PID/start witness. There is no automatic service restart/stop
or safe "kill everything" command. Stopping a host with live CLI processes can leave uncertain
ownership/effects; never treat a disappearing pane/socket/PID alone as permission to replace them.

## Verification and activation

Offline (no inference):

```sh
PYTHONDONTWRITEBYTECODE=1 /mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/.venv-wsl/bin/python -m pytest scripts/test_claude_headless_host.py scripts/test_claude_headless_launch.py -q -p no:cacheprovider
```

Owned U03 native smoke on CLI2.1.299: three short Haiku/low turns, two-turn recall, exact echo,
Write approval/sentinel, genuine model-facing Workflowy ping, Max account and no overage. A
no-user-input same-UUID resume/read-only native get_settings smoke verified Haiku/low and effective
compaction/memory/fast off, watchdog on and absent positive capacity-wait cap. Public controls remain
U04. Both native generations exited0 with owners gone; no production service was restarted.

Workflowy ping does **not** activate/prove U02's 500K-character catalog metadata. Dan's separate idle
daemon/catalog deployment and model-facing large-read gate remain pending per [ap:51LMDW] U02.
This transport alone does not make the pane Manager usable; U04–U06 still have assigned work.
