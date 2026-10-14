# Headless native Manager — launch, pane Send and operation

This is the pane-independent Manager seat's operator surface: a deterministic **body-only Manager
prompt** for the persistent Claude host, and a **thin launcher** that asks an already-running host to
launch or resume one native Manager session. It composes text and submits one exact host request; it
runs no inference, starts no process of its own, sends no message and installs nothing global. The
pane now provides live viewing and registered Manager Send/controls. The host provides correlated `interrupt`, `set_model`,
`apply_flag_settings`/`apply_effort` and `get_settings` with native applied readback; see
[host contracts](claude-headless-host.md). Launch alone never starts a model turn.

## The composed prompt

Source: `agents/agent/manager.md` — the body below its YAML frontmatter is the whole Manager system
prompt. `scripts/claude_headless/manager.py::compose_manager_prompt` produces the native version:

* **Body only.** The frontmatter (`description`, `mode`, `model`, `permissions`) is removed, so no
  OpenCode agent metadata reaches a native prompt.
* **Native mechanics.** Five exact doctrine passages that described OpenCode-only mechanics are
  replaced (each anchor must match exactly once, or composition refuses): the native Workflowy tool
  names and native connection reporting; `context_status` bound explicitly to native
  `mcp__context__context_status` with no arguments; OpenCode's oversized-output stub and `read` limits
  (Claude Code's own Read limit and saved-result handling instead); and OpenCode's `grep`/`glob`
  tool descriptions (Claude Code's own Grep and Glob).
* **Native runtime section.** An adapted closing section derived from the generic WSL manager
  guidance, with its terminal-only directions removed: no `/context`, no Remote Control, no pane
  history page. It keeps the OpenCode `oc.sh` dispatch bridge (conductor/worker dispatch — the
   `fresh` / `scouted` routes from this Manager; OpenCode `fork` still needs an OpenCode source) and states explicitly that a native Claude
  session UUID (`cc-…`) or native transcript id never goes through OpenCode's fuzzy `ses_`
  resolvers, and that OpenCode never drives, resumes or forks the native conversation.
* **Context overlay.** `claude_headless.context.RUNTIME` follows the runtime section, preserving
  the no-argument role-tool duty with the explicit native name, native provenance and unknown/stale rule.
* **Everything else is the source doctrine, unchanged** — the Manager role, the Workflowy doctrine,
  the Toolkit and initiative, the guardrails — verified by tests that recompose the source body with
  only the declared overrides and by a doctrine-line survival check.

The composer returns the text plus its evidence: `source_path`, `source_sha256` (the doctrine file's
bytes), `prompt_sha256` (the composed text's bytes), `bytes`, and the applied override names.
Composition is deterministic and fail-closed: doctrine drift (a missing override anchor or missing
frontmatter) refuses loudly instead of silently composing a stale prompt.

## Commands

From WSL (stdlib Python only; the host socket is a POSIX Unix socket; from a Windows shell, prefix
with `wsl bash -lc "…"`):

```sh
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_host.sh start
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_manager_headless.sh prepare
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_manager_headless.sh launch \
  --model claude-opus-5-5 --effort high
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_manager_headless.sh resume \
  --uuid 3ae84e1e-0d58-47d4-97a9-6111eba2a11d
```

* **`prepare [--out FILE]`** — compose and print `source_sha256`, `prompt_sha256` and `bytes`;
  optionally write the prompt privately (0600 on POSIX). No host call, no process, no inference.
  Use it to pin or review a prompt revision before launching, and as the prompt-hash evidence for
  later units (e.g. native context qualification).
* **`launch --model M --effort E [--uuid U] [--cwd DIR] [--agent A] [--program P]
  [--socket-handle S] [--parent P] [--workflowy-url URL]`** — compose, then exactly one host
  `launch` with `role: Manager` and `resume: false`. Model and effort are required and explicit; a
  fresh canonical UUID is allocated unless `--uuid` gives an exact one (canonical or `cc-…`;
  prefixes, short forms and other spellings are refused). `--cwd` defaults to the manager-sessions
  folder; the provenance flags are optional. The launch is asynchronous: the host returns its
  registered record (`state: launching`/`initializing`) — readiness is read with
  `claude_host.sh call state`, never assumed from this command's exit.
* **`resume --uuid U`** — read host state for the host-owned UUID, then exactly one host `launch`
  with `resume: true`. The exact stored prompt snapshot (`prompt.md`, verified against the record's
  `prompt_sha256`) and the stored `cwd`/model/effort/role/provenance are used; nothing is
  recomposed, `--model`/`--effort` are not accepted and the endpoint is not overridden — the stored
  configuration governs, and the host itself refuses a resume whose regenerated snapshots no longer
  match the stored ones.

**Nothing is sent.** A turn is a separate explicit host action (`send`) with an exact message UUID
and generation. The launcher never sends, never re-sends and never answers for Dan, and every
success payload says `"sent": false`.

## Limitations and what is not claimed

* **Controls are host operations, not launcher flags:** `interrupt`, `set_model`, `apply_effort`,
  `apply_flag_settings` and `get_settings` have durable correlated receipts. Requested choices
  are never substituted for native `get_settings.applied` proof; a mismatch/pending operation blocks Send.
* **Native context (blocked for unattended roles):** new launches explicitly load the local context
  MCP beside Workflowy, `mcp__context__context_status` with no arguments. Installed2.1.299 mixes local
  estimates into `totalTokens` and may withhold final API usage until the tool returns; real tool-time
  reads therefore returned UNKNOWN/null, never guessed zero. The guarded operator API can measure
  a verified completed API boundary; that is not a substitute unattended tool-time guard. The shared
  profile authority/launch target is used only on qualified readings. The supervised Manager remains
  usable under Dan's own context watch. See host contract for the exact blocker; U08+ rollout stays
  disabled. Old sessions keep their original prompt/MCP snapshot; do not retrofit them.
* **No seats:** the pane's Manager path is implemented; no Claude program/seat/registry wiring is added.
* **Nothing global:** the host writes only its private per-run state; the Max login, global Claude
  settings and OpenCode stay untouched. `map.refresh`, restarts and global settings are never this
  tool's job.
* **A live host is required** for `launch`/`resume`; an unreachable socket fails with a transport
  message and exit 1. `prepare` needs no host at all.

## Production activation and daily use (U06 prepared, not activated tonight)

Do this at Dan's **idle boundary**, saving unsaved dictation externally first. No worker restarted
the production pane, host, Workflowy daemon or OpenCode. The live whole-Workflowy-result check and
Dan's physical forty-input scanning/dictation review are still open; offline/browser fixtures do
not close them. The supervised Manager does not depend on native seats or a fabricated context tool.

1. **Activate U02 first, when all agents/Cartographer work is idle.** Follow [ap:51LMDW] U02 /
   deployment reference `3a35e51b`: stop Windows connector/shim FIRST, then daemon8766, broker8765.
   PowerShell: `& "E:\__daniel347x\__Dan_Root\__repos\workflowy-nexus-mcp-tools\scripts\Clear-WorkflowyNexusCache.ps1"`.
   Restart using Dan's existing private `npx @typingmind/mcp <existing-token>` command (never publish
   the token). Confirm port8766 and installed NEXUS commit `1d30db667eee47cc9c7a09c06a77cfd34d767774`.
   This tools/list change requires an idle OpenCode catalog refresh, **not during any worker run**:
   `wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/restart_oc_server.sh"`.
   Reattach with `opencode attach http://127.0.0.1:4096`. This is the separate metadata activation,
   not a normal pane/Manager restart requirement.
2. **Pane only**, WSL:

   ```sh
   C=/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion
   bash "$C/transcription-pane/start.sh" stop
   bash "$C/transcription-pane/start.sh"
   ```

   Reload the SAME `http://127.0.0.1:9911` profile/origin; `localhost` is separate storage. Never clear
   site storage. Choose Claude in a full-width tab (leave Chrome's CodeNomad split view).
3. **Start/check the independent host explicitly**, then launch a new Manager using the commands
   above with explicit model/effort, e.g. `claude-sonnet-5-5/high` for an inexpensive first check.
   If a host already owns sessions, use it; do not start a competing host or restart it blindly.
   `health` verifies readiness of IPC, not native initialization. `launch` returns an execution ID
   `cc-UUID` and generation; `state` must show Max-confirmed ready and applied settings before Send.
   Select its **Manager** row → **Use for target** in the integrated viewer. Browsing alone sends
   nothing. For an existing host-owned conversation whose old owner is proved gone use
   `bash "$C/scripts/claude_manager_headless.sh" resume --uuid EXACT-UUID`; never select a transcript
   and assume it has been adopted. Lost/unknown owner is an incident, not permission to replace it.
4. Dictate → Refine (existing independent API billing/settings) → Send (native Max inference).
   Read the exact replay ACK separately from accepted/started/completed/uncertain. Use native
   **Apply model / Apply thinking**, then inspect **effective** readback; these are not Refine
   controls or persistent global defaults. Wait keeps draft/no queue. Explicit Interrupt preserves
   partial effects and needs result/task settlement evidence. Reload/restart the pane at idle:
   CLI stdin/lifetime belongs to the independent host, not the browser.

### Activate live thinking and activity (U06b)

At an idle pane Send/Refine boundary, save dictation externally, stop/start the pane using step 2
above, and reload the **same** `http://127.0.0.1:9911`. The selected host session now shows streamed
text, an expanded live thinking-summary disclosure above the reply (collapsible after), early tool
bars, and a ticking activity/last-event indicator. Stored summaries use the same disclosure.
The Thinking token count is the native display estimate, not measured context or billing.
Signatures, omitted and redacted bodies never become readable thinking. Result records are small
end-of-turn receipts, not another copy of the assistant reply. The left model/thinking badge says
**applied** only from native verified readback; otherwise **pending**. No OpenCode restart is needed.

Viewer changes work with the existing host feed, but an already running native process cannot gain
the new launch flag. If the production host predates U06b, it must load the changed launcher before
it can launch/resume with summaries. **Do not restart an occupied host.** At Dan's deliberate idle
boundary, inspect `list`, settle all sends/controls/background tasks/recoveries, and explicitly
`close_input` each owned session with its exact execution ID/current generation (recipe below).
Wait for each state to show native exit and `owner:"gone"`; compare every recorded PID/start witness
against `/proc`. Retain exact UUIDs and receipts. Only once **all** native owners are proved gone,
read `health` and compare the host PID/start witness before an explicit operator SIGTERM. Start the
host using step 3; confirm its new health. Never close/kill/restart because of silence or a pane outage.

After the explicit session-close review, this final operator guard refuses to signal a host if any
owner remains or its PID/start witness changed (run from the companion repository):

```sh
PYTHONPATH="$C/scripts" python3 - <<'PY'
import os, signal, time
from claude_headless.client import Client
from claude_headless.host import witness
c = Client()
rows = c.call('list')
assert all(r.get('owner') == 'gone' and r.get('state') == 'exited' for r in rows), 'native owner remains'
assert all(not any(r.get(k) for k in ('pending_message_uuids', 'setting_control_pending', 'background_unsettled', 'pending_recovery', 'pending_escalations')) for r in rows), 'unsettled work; review first'
assert all(not r.get('process_witness') or witness(r['pid']) != r['process_witness'] for r in rows), 'native PID witness remains'
h = c.call('health')
assert witness(h['host_pid']) == h['process_witness'], 'host witness changed'
os.kill(h['host_pid'], signal.SIGTERM)  # Dan's explicit idle deployment, never a watchdog
while witness(h['host_pid']) == h['process_witness']:
    time.sleep(.1)  # observe explicit host exit before starting its replacement
PY
bash "$C/scripts/claude_host.sh" start
printf '{}' | bash "$C/scripts/claude_host.sh" call health
```

Then preserve this Manager's conversation with an explicit resume:

```sh
bash "$C/scripts/claude_manager_headless.sh" resume --uuid "$UUID"
# Or deliberately start a new conversation instead:
bash "$C/scripts/claude_manager_headless.sh" launch --model claude-sonnet-5-5 --effort medium
```

Use the exact stopped host-owned UUID, not a transcript title or prefix. Resume keeps its stored
prompt/settings/MCP and current verified model/effort; the new native process adds
`--thinking-display summarized`. Check the new generation's `launch.thinking_display_requested`,
ready state and applied readback, reselect its Manager row, and **Use for target**. Prior empty
thinking blocks stay unavailable; new nonempty summaries stream on subsequent turns. This switch
does not retrofit prompts/MCP, grant unattended seats, change Refine billing or enable paid overage.

### Receipt, incident, resume and stop commands

Use private file-first JSON rather than prompt text/credentials in shell argv. Substitute only
the exact values returned by this host; example IDs elsewhere are not live authority.

```sh
C=/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion
umask 077
Q="$HOME/.local/state/opencode-companion/claude-manager-review"
mkdir -p "$Q"
ID='cc-<exact-native-uuid>'
GEN=1 # use current state generation, not an assumed value
printf '{"execution_id":"%s"}\n' "$ID" > "$Q/state.json"
bash "$C/scripts/claude_host.sh" call state --file "$Q/state.json"
printf '{"execution_id":"%s","message_uuid":"%s"}\n' "$ID" '<pane-message-uuid>' > "$Q/receipt.json"
bash "$C/scripts/claude_host.sh" call receipt --file "$Q/receipt.json"
printf '{"execution_id":"%s","request_id":"%s"}\n' "$ID" '<pane-control-request-id>' > "$Q/control.json"
bash "$C/scripts/claude_host.sh" call control_receipt --file "$Q/control.json"
bash "$C/scripts/claude_host.sh" call incidents --file "$Q/state.json"
bash "$C/scripts/claude_host.sh" call recoveries --file "$Q/state.json"
```

Page incidents using the returned cursor while `has_more` is true; raw logs are private under
`~/.local/state/opencode-companion/claude-headless/<UUID>/gNNNNNN/`. Review result.errors,
permission denials/tool errors, pending escalations, recovery and background tasks; success/exit0
is not acceptance. To acknowledge an inspected incident: `resolve_incident` with execution_id,
incident_id and a nonempty disposition in a private JSON file. To disposition/cancel only a still
scheduled recovery: `resolve_recovery` with execution_id, recovery_id and disposition. Claimed
uncertain operations are not cancelled/replayed by acknowledgement. Preserve exact original and
submitted text/UUID; a missing receipt or lost response means **query, never resend**. Browser keys
`pane_claude_send_v1` / `pane_claude_control_v1` retain the operation IDs; no automated erase/reset.

For a deliberate native interrupt outside the pane, use `call interrupt` with a private file
containing execution_id, generation, authority (e.g. `Dan explicit operator interrupt`),
cancel_queued:true and optional reason; inspect its request_id/control_receipt and result/tasks.
There is no silence-based kill/interrupt or automatic recovery purchase/auth change.

**Close only this idle Manager:** after receipts/background work are settled, write
`{"execution_id":"cc-UUID","generation":N}` privately, then
`bash "$C/scripts/claude_host.sh" call close_input --file /absolute/private/close.json`.
Read state until explicit exit/owner gone; `input_close_queued` is not proof. Resume later with the
same UUID/stored prompt/config. There is no stop-all command; normally leave the host running.
If the host itself must be stopped, first prove *all* its native owners gone and compare the
health PID/start witness before an explicit operator SIGTERM. Never stop/restart it to repair a
slow turn or a pane outage; disappearing IPC does not prove its inherited native owner locks gone.

### Remaining live acceptance (after Dan's restart)

* New Max session: record actual CLI version, sanitized `claude.ai/firstParty/max` auth + native
  Max account, selected model/effort and applied readback/actual assistant model; verify no overage.
  Native `total_cost_usd` is a list-price estimate, **not paid API cost**. Prefer Haiku/Sonnet; one
  brief selected Opus Manager check remains open. No new U06 inference was run before activation.
* Verify all eight fresh Workflowy tools/list definitions carry integer
  `_meta["anthropic/maxResultSizeChars"]:500000`. Save an exact private baseline/hash of an
  authorized real 200–350 KB note (prior target [ap:CJM7EH]). Ask the new Manager for exactly one
  `mcp__workflowy__node` read with `max_lines:0,with_line_numbers:false`, no file/artifact/second
  reads; request INLINE/SPILLED plus unprompted latter-half/tail quotes. Pair by tool_use_id and
  compare **the entire baseline** inside native `user.message.content[]` model-facing tool_result,
  not stdout diagnostic `tool_use_result`, an inspector or an artifact. Keep private evidence,
  size/hash/auth/model/effort/catalog identity. Above native 500K chars use honest windows/artifacts.
* In the pane: Refine/Send, inspect long JSON/Readable/raw Copy, change model/thinking with readback,
  reload at idle, refuse worker/history Send, then return to OpenCode and check Send/Refine/inspection.
* Dan's short physical review: scan **forty input previews within one second**, click the standout
  call, read multiline JSON as a document, compare raw Copy, dictate while tools arrive, and check
  scroll/focus/density/3–5-line bars at his normal width. Automated fixtures are not this ergonomic proof.

## Verification (offline, no inference)

```sh
PYTHONDONTWRITEBYTECODE=1 /mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/.venv-wsl/bin/python -m pytest scripts/test_claude_headless_manager.py -q -p no:cacheprovider
```

The tests read the real doctrine file, exercise the launcher only through a recording fake client
and its pure builders, and start no process. They assert: no frontmatter; the composed body is the
source body with only the declared overrides; key doctrine lines survive; no terminal/Cockpit tokens
(`tmux`, `TUI`, `Arm`, `Release`, `Remote Control`, `/context`); explicitly bound native context with
unknown/stale refusal rather than a fabricated reading; the
native names and the intact `oc.sh` bridge with the no-native-UUID-fork rule; both hashes and the
override manifest; drift refusal; that `launch` requires model/effort and calls only `launch`;
that `resume` uses the stored snapshot (and refuses a changed one or a non-Manager record) and never
substitutes today's prompt; that nothing ever calls `send`; and that `prepare` writes the prompt
without any host call. The file also passes on Windows Python (no POSIX imports), so the normal
Windows suite can collect it.
