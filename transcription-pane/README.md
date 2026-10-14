# transcription-pane: Transcription Control for OpenCode

## Claude cockpit: ordinary daily flow

Qualify **once per cockpit source tree, Claude Code major version and launch
configuration**, not once per conversation or process. After that, a new Manager
conversation needs only this command (from the companion repository):

```sh
python3 transcription-pane/claude_controller.py launch --production
```

The existing fixed-argv delegate works too:

```sh
bash /mnt/e/__daniel347x/__Dan_Root/__repos/manager-sessions/claude/start-manager-wsl.sh --production
```

Defaults are Opus `claude-opus-5-5`, effort `xhigh` (the manager-sessions launcher
passes `--effort high`, the everyday level; add `--effort medium`, or any level up
to `max`, to override), permission `default`, and the Manager working folder. Each launch gets a unique run name/private directory;
`--model`, `--effort`, `--permission`, `--cwd`, `--root`, `--run-name` and
`--state-dir` remain explicit overrides. Deliberate startup resume adds
`--resume UUID`; it uses the same build proof/self-check, not a new qualification.
Keep the foreground supervisor running while that native process is in use.

The launch self-check sends **no prompt and uses no inference**. It corroborates
the private tmux process/server/pane/start identities, kernel-owned writer lock,
correlated SessionStart/statusLine telemetry, and launch-local hooks/strict MCP
configuration. Only then is the run published in private `current-production.json`.
The installed pane follows it on its next binding/status read; **no per-launch N4
stop/start** is needed. Select Claude, then click **Use current Claude conversation**
once. Drafts and delivery receipts are retained; old targets/cursors/arms are not
carried into the new conversation. `CLAUDE_CONTROLLER_RUN` remains an explicit
fixed-run override; omit/unset it to use automatic production-run following.

For another conversation inside the same native process, Release input and use
official `/clear` or `/resume` in its terminal. SessionEnd does not itself mean the
process died. A fresh correlated SessionStart/statusLine and writer self-check
rebind the new UUID/transcript with a fresh FileEpoch, without N1–N3. Click **Use
current Claude conversation** again. A cached same-UUID resume also gets fresh
handles. Process death, changed pane/server/start identity, telemetry corruption,
source/configuration changes or writer-lock loss still withdraw input.

Same-major Claude Code updates/reinstalls are trusted after the self-check: a
receipt for X.y.z covers X.*.*. Each launch records its **actual** version/build.
A background auto-update during a conversation changes nothing: the controller
checks the binary the running process executes (`/proc/PID/exe`), not the
`~/.local/bin/claude` link the updater moves, and tolerates the old version file
being removed. The next launch simply runs the new version under the same receipt.
Unrelated companion commits during a conversation do not withdraw input either; only
the covered files' bytes count.
Major changes, changed committed bytes of the two native-facing files
(`claude_controller.py`, `claude_reader.py`) or changed model
family/permission/hooks-statusLine configuration require one new qualification.
Everything else (the pane's server and browser files, the preflight harness, the
CodeNomad extension, the Manager prompt, the launcher scripts, other commits and
documentation) is outside the content-addressed source tree, so changing it never
demands a new qualification. A new machine or a deleted private state folder needs
one, because the receipt is local and never copied. Refusal explains the mismatch and prints the single re-qualification command.
No login, folder trust or permission approval is auto-answered or rewritten.

### Claude Code 2.1.2xx transcript format

The reader accepts two changes since 2.1.185. A pasted prompt is stored, and reported by the
UserPromptSubmit hook, as `<pasted_content id=X>`…`</pasted_content id=X>`; `unwrap_paste` recovers
the prompt exactly as sent, and only a prompt that is exactly one wrapper is unwrapped. Session
bookkeeping records with no conversation identity (`agent-name`, `atis-latch`, `cost-state`, and
any future kinds) are ignored; an unknown record that carries a uuid, parentUuid or message is
still refused.

### Claude Code's startup questions

Until Claude Code reaches its prompt (statusLine telemetry), an interactive launch or
qualification shows any startup question Claude Code asks (folder trust, first-run
offers) in the launching terminal, using Claude Code's own screen, and sends exactly the
key the human types: Enter, `down`, `up`, a number, `esc`, `type TEXT`, or `skip`
(`relay_startup_dialogs`). Nothing is auto-answered. A non-interactive launch in a folder
Claude Code has not trusted refuses at once with the one-time command instead.

### Once per build: attended N1–N3

On the committed installed source, run this in an attended WSL terminal:

```sh
python3 transcription-pane/tools/claude-preflight.py --qualify-build --attended --allow-inference \
  --model claude-opus-5-5 --effort xhigh --permission default \
  --control-model claude-sonnet-5 --control-effort medium --persistence-consent \
  --cwd /mnt/e/__daniel347x/__Dan_Root/__repos/manager-sessions
```

`--control-model` and `--control-effort` must differ from `--model` and `--effort`: Claude Code
reports nothing for a switch to the value already in effect, so the control could never be
observed. The model control saves Sonnet as Claude Code's default for new sessions; switch
back afterwards with `/model claude-opus-5-5` in any Claude Code session.

This one command runs the bounded N1–N2 owned-exit checkpoint, then fresh N3. Follow
the printed terminal/browser instructions; the two invocations' small prompt bounds
are unchanged. Actual busy/modal, full NEW-record delivery, Workflowy tool/result,
effective startup and consented direct-control/cockpit observations remain required.
Neither an offline test nor a flag grants input. Existing separate `--phase N1-N2`
and `--phase N3 --exit-proof DIRECTORY` commands remain available.

Completed N3 seals `build-evidence.json` plus a content-addressed build receipt
under private `~/.local/state/opencode-companion/claude-cockpit-tests/qualifications`.
Its original records, telemetry and operation journals remain evidence and must not
be deleted. Claude Code's own copy of the qualification transcript is not needed: Claude
Code deletes transcripts after `cleanupPeriodDays` (30 by default), and a sealed receipt
rests only on this private evidence. A commit that does not touch the two covered files
may land between the N1–N2 and N3 stages without failing the qualification. Default N3 closes its test process and transient MCP config; the build
receipt survives. Optional N3 `--continue-production` retains that live process
after the exact CONTINUE assertion and publishes it. Qualification/production
receipts, full intended prose and token-bearing transient MCP config are **never Git
data**. A new launch always checks itself; it does not revive the old process.

### Per-operation safety stays unchanged

**Arm & Send** still requires the exact official terminal at an empty normal prompt
and sole input ownership. The seamless/automatic per-message Arm proposal is not
implemented. Fresh model/effort consent is still required for each direct operation;
one proved effort round trip supports **low, medium, high, xhigh and max**, and models
remain per-tested value. Max needs no separate proof: Claude Code's own `/effort` text
says "'max' is session-only and is not written", and `--effort` is a current-session flag.
Applying the already-effective effort is zero input, no operation/applied receipt.

Every Send needs one exact NEW genuine reader record extending its original
chain/FileEpoch **and** one prompt hook whose helper invocation began strictly
after the durable operation-start clock boundary. A delayed older identical
terminal prompt/hook cannot confirm it. HTTP/tmux ACK is pending, not acceptance.
Uncertainty retains text and blocks new native operations globally; no automatic
resend, second Enter, permission answer, default rollback or journal abandonment.
Read status is GET-only. Release hands input to the official terminal, never frees
an unresolved operation. Refine/provider settings and OpenCode routing are separate.

Fresh zero-record conversations have a private reader-issued empty root target;
the cockpit never creates a transcript or invents an accepted record. Refine reads
that root's uniquely extending main prose; a fork remains blocked, not guessed.
Reader/source/body/page/record limits and exact lexical snapshots remain unchanged.
The 256 MiB index-summary / 100,000-record ceilings expose **Later history not
indexed** for the indexed prefix; complete target/context checks still refuse an
incomplete index. No forward eviction traversal past those ceilings is implied.

### Installation and offline checks

Install the accepted source and restart the pane **once for this server update**
at an idle boundary, preserving unsaved dictation and unresolved journals. That is
software activation, not a per-conversation N4 ritual. Use the same
`http://127.0.0.1:9911` origin/profile. Never restart OpenCode/proxy/Workflowy for
this change. Source rollback cannot undo accepted text or persistent defaults.

The implementation is offline-tested; no native qualification, inference, live
pane restart or physical ergonomics check is claimed by those tests. Full declared
offline checks are under **Checks** below. The older milestone records below are
historical delivery evidence, **not current qualification/activation instructions**.

## U3 final offline delivery — tested, not activated; native N1–N3 NOT RUN

The complete offline voice/control implementation and final contract reconciliation
are submitted in RESULT [ap:08LOTY], with the cumulative symbols in [ap:27UPJ6].
Conductor acceptance/ordinary FINAL is next, not worker certification. Native input
is **HELD**: no actual native acceptance, control/default, modal or no-shell proof
was acquired in this unattended assignment. Do not log in again; Linux subscription
login was already resolved by Dan. Offline/synthetic/Chrome evidence is not N1–N3.

### Operating the delivered surface

Use ONE editor at `http://127.0.0.1:9911` and `/sessions` on the right, with the same
profile/origin. `localhost` has different recovery/provider storage. Dictate normally;
Wispr supplies typing, not this app. Backend/target pill is routing authority.
Browsing and Inspect NEVER target, launch or resume Claude. Windows/unbound histories
can provide valid main-prose Refine context but cannot Send. Deliberate **Refine
without conversation context** is an explicit choice, not an outage fallback.
Refine uses your existing independent provider/API-key/model/prompts/dictionary;
native subscription inference does not replace it. Tools/thinking/trace text is not
Refine context. Native cache/unknown effort is `—`/unknown, never invented zero/Default.

Once the exact native generation/build is actually qualified, **Arm & Send** names
the UUID and full intended prose. Observe that exact official terminal at a normal
EMPTY prompt with sole controller ownership and only read-only observers. It is a
one-shot attended precondition, not atomic modal detection. Known busy/permission/
dialog/unknown, changed identity/client/source or an unresolved operation blocks.
Release for official approvals/menus/picker; handle them ONLY in the official
terminal, then revalidate and rearm. Stop, short TTL or a local checkbox never enables
input. No automatic permission answer, queue, second Enter or POST/input retry exists.

Before input, full untrimmed original and additive native receipt are verified.
Boundary trim alone determines intended text; internal Unicode/blank lines/tail
are intact. Leading `/`/`!`, CR/terminal controls or invalid Unicode visibly refuse.
Literal quotes/dollars/backticks/semicolons are prose, never shell interpolation.
HTTP200/paste ACK is PENDING, not acceptance. Pending/uncertain preserves text and
last-sent, globally blocks native Send/control but permits independent Refine/history/
inspection. **Read status** is GET-only. Inspect exact transcript/terminal, wait or
Release; never blindly resend. Manual abandonment/resend requires Dan/Conductor's
explicit duplicate-warning recovery decision; there is no automatic abandon route.

NEW exact eligible record plus newer correlated prompt provenance confirms acceptance,
not successful inference. It saves intended last-sent; box clears ONLY if full bytes,
draft/target/page revisions and active submission still match after clipboard await.
Edit/restore/Refine/retarget/reload/new submission retains the current draft and focus.
Storage/clipboard failure is visible; failed clear-save can restore already-sent text
on reload. Native runtime failure AFTER acceptance does not authorize retry.

Direct `/model` and `/effort` are separate from OpenCode/Refine settings. Model values
remain individually qualified; a proved direct effort round trip qualifies all four
non-max levels for this binding/build as described above. Fresh per-operation consent
discloses USER model / PER-MODEL effort default effects; launch is NOT consent. Max
remains unavailable without actual behavior/persistence evidence. Requested is not
effective: newer correlated native evidence decides applied/fallback, never old timer
data or command echo. Cache/modal requires Release/official handling; no hidden
default read/rewrite/rollback. Official session-only picker is terminal work, not an
acknowledgment of the different browser direct-command path.

One held inspector/one preview core remains independent during all of this. Raw Copy
and KiB count the retained stored data, not provider tokens or lost pre-stub originals.
Artifact view/Copy is explicit and separately labeled. Missing/limit/stub/unsupported
states remain honest; formatting limits fall back to COMPLETE raw/Pretty, not prefixes.

### Activation and rollback receipt — FUTURE Manager/Dan only, NOT RUN

1. Obtain Conductor acceptance and explicit idle authorization. Record the chosen
   committed companion/secondary source and native build. Save important unsaved text
   externally; original-history (10/2MiB UTF16) and browser receipts are bounded local
   recovery, not an archive. Preserve current native journals/evidence independently.
2. No Send/Refine/control or pending/uncertain native operation may be in flight.
   Do not delete `active.json`, receipt files, native transcripts, settings or site
   data to manufacture an idle boundary. Unresolved operations need human disposition.
3. Install/use the accepted committed files at the coordinated checkout; server changes
   require the existing pane-only restart below. Do NOT restart OpenCode/proxy/Workflowy.

```sh
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/transcription-pane/start.sh stop
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/transcription-pane/start.sh
```

4. Reload SAME `http://127.0.0.1:9911`/profile left; open
   `http://127.0.0.1:9911/sessions` right. Separately reload unpacked extension0.1.12 in
   `chrome://extensions` and CodeNomad if the accepted shared-core package is not active.
   No used page injection/reload or these commands happened in this implementation.
5. Verify saved draft/recovery/provider choices, explicit backend/target, history and
   held raw Copy/focus, OpenCode follow/manual/thinking/queue/Send, then attended Wispr/
   physical split-view ergonomics at N4. Native capability stays held absent exact live
   generation proof; read-only activation is NOT usable-native completion.

Rollback source reference is accepted U2 **7230758a00e95e92f517e5f7b276b564b3f55a34**
(secondary446186eb unchanged). At the same authorized idle boundary, preserve unsaved
draft externally and all private unresolved journals/accepted receipts/default effects.
For source-only rollback, Manager reviews the scoped diff and can restore these exact
production files from that accepted pin, then commit/push the coordinated rollback:

```sh
git restore --source=7230758a00e95e92f517e5f7b276b564b3f55a34 -- \
  transcription-pane/claude_controller.py transcription-pane/claude_reader.py \
  transcription-pane/server.py transcription-pane/static/app.js \
  transcription-pane/static/index.html transcription-pane/static/style.css \
  transcription-pane/tools/claude-preflight.py transcription-pane/README.md
```

Do not reset the whole repository/unrelated host work, attach the old controller to
an unresolved new journal or resume another native generation to infer acceptance.
Old U2 native input is disabled; rollback does not reconcile/erase the new private
operation. Retain it for human inspection with matching current evidence/source.
Restart/reload the pane only as above after disposition; reverting source NEVER
undoes native accepted messages or persistent defaults. No automated default/transcript
rollback or blind resend. No secondary/extension rollback is required by U3 because
their bytes are unchanged. These are handoff commands, not worker execution authority.

### Attended qualification path and future commands

The implementation below is CURRENT. Later explicitly named U1/U2/U3 incremental
sections are preserved HISTORICAL milestones; their old “unimplemented/partial”
statements describe those increments, not a missing final engine/UI/proof path.

The SAME controller/preflight now implements `--phase N3`, not a permanent
`_browser_qualified=False` stub. **There is no production qualification here:** no
attendee, private native launch, token configuration, inference or persistence
consent was supplied. N1/N2/N3 remain **NOT RUN**, native input held, not activated.
The whole-U3 offline matrix/manifest/provenance/operating handoff is now reconciled
in the same RESULT. Essential native evidence remains absent, not relabeled offline PASS.

Capability is a proof for ONE exact committed source/build/native generation:
companion and secondary commits/trees plus consequential source SHA256s, native
executable path/hash/stat/version, private server/socket/pane/process/start/cwd/
UUID/path/launch hash, original reader epoch/logical prefix and exact accepted
record, real prompt/modal telemetry prefix, and a prior owned **no-shell exit** on
the SAME source/build. Every input stage rechecks the current proof. Source/build/
generation/path/epoch changes withdraw input; journal lookup/release remain usable.
No environment/config/HTTP/launch boolean can unlock it. A persisted N3 attempt
cannot survive restart. A final proof additionally verifies four actual durable
operation receipts: two confirmed NEW-record/provenance sends and two applied
consented direct controls. A requested value, timer, mock PASS or print-mode MCP
receipt is not that proof.

The isolated N3 cockpit uses the production Handler/assets/controller on a NEW
ephemeral loopback listener and a fresh browser profile, never the used9911/9899
pages. Discovery/indexed reads are restricted to the exact owned native UUID/path;
OpenCode proxy/Send/watcher routes are refused in this test listener. Other native
histories are not scanned. Normal served reader/OpenCode behavior is unchanged.
Large stored-call fixtures remain OFFLINE evidence, not extra paid native probes.
Before its input capability appears, N1's actual Manager/Workflowy/record/
effective evidence and N2's actual busy refusal and detected after-arm modal /
release/revalidation must be observed. Missing/undetectable modal evidence blocks
N2 for Conductor/Dan's consequential choice; TTL/Stop/assertions never solve it.
Only this coordinator instance has a nonpersistent **ISOLATED N3 TEST ONLY**
attempt. Its engine allows at most two <=2KiB browser prompts requesting <=128-token
replies after the one small N1 probe, and one attempt per selected model/effort
control. Failure consumes the attempt; no extra IDs/retry/queue bypass the bound.
The UI's scope caption alone cannot grant input. Actual browser context/Refine,
history/held inspection and unchanged-versus-retained draft outcomes also need the
attendee's observation. Native receipts corroborate acceptance/effective settings;
physical Wispr/split-view ergonomics remain N4, not automated proof.

Model/effort support is now enforced AUTHORITATIVELY before Arm and before each
input stage, then projected as `capabilities.nativeControls.model/effort`. Only the
actually requested/applied tested model values enter final model support; one NEW
consented direct effort round trip qualifies all four non-max mechanism levels. Direct
model saves may affect the USER default; non-max effort may affect the PER-MODEL
default. Separate CLI AND attended PERSIST assertions AND per-operation browser
consent are required. No hidden rollback/settings reads. `max` is supported with the
disclosure `MAX_SESSION_ONLY` (Claude Code never writes it as a default). Candidate lists, startup flags and picker
observations alone still do not imply support. The reader admits an observed candidate version only for the exact
qualified native source/epoch; unknown layouts/replacement still refuse and the
general reader/200K operation bounds remain, not the small probe's8KiB limit.

### Future attended commands — NOT RUN; require a new explicit native/runtime grant

First obtain a bounded, attended private checkpoint/no-shell receipt on the FINAL
committed source/build. The historical U1 receipt lacks these new pins and cannot
qualify changed code. Use a NEW run name/state directory beneath the granted
private `~/.local/state/opencode-companion/claude-cockpit-tests` root:

```sh
python3 transcription-pane/tools/claude-preflight.py --phase N1-N2 --attended --allow-inference \
  --model claude-opus-5-5 --effort xhigh --permission default \
  --cwd /mnt/e/__daniel347x/__Dan_Root/__repos/manager-sessions \
  --run-name U3-exit-UNIQUE \
  --state-dir /home/daniel347x/.local/state/opencode-companion/claude-cockpit-tests/U3-exit-UNIQUE
```

That recipe uses at most two small prompts and an official SESSION-ONLY picker,
then verifies its OWNED native pane dead/no shell. It may honestly report N2
BLOCKED for unobserved direct/modal cases while supplying the narrower N1/no-shell
witness; N3 separately must observe those cases, never promote that blocked gate.
Only after explicit direct-default consent and a separately agreed small smoke
budget, run the new fresh-generation N3 recipe (at most three small native prompts
in this invocation; do not confuse the two invocations' combined usage):

```sh
python3 transcription-pane/tools/claude-preflight.py --phase N3 --attended --allow-inference \
  --model claude-opus-5-5 --effort xhigh --permission default \
  --control-model claude-sonnet-5 --control-effort medium --persistence-consent \
  --exit-proof /home/daniel347x/.local/state/opencode-companion/claude-cockpit-tests/U3-exit-UNIQUE \
  --cwd /mnt/e/__daniel347x/__Dan_Root/__repos/manager-sessions \
  --run-name U3-native-UNIQUE \
  --state-dir /home/daniel347x/.local/state/opencode-companion/claude-cockpit-tests/U3-native-UNIQUE
```

The operator follows printed read-only tmux observation instructions, handles
official approvals ONLY after Release, opens the printed ephemeral cockpit/history
in a new profile, and conducts the four instructed browser operations. A Refine
provider is independent and requires its own cost/credential authorization; the
native CLI is never a provider substitute. Decline any unavailable step. The
tool does not retry, guess fallback support, buy giant/branch/offload probes or
silently narrow completion. Private `preflight-evidence.json` and
`qualification.json` contain sanitized metadata/hashes plus receipt references;
private operation journals retain intended text and must never be committed.
Without --continue-production, final no-shell exit closes the isolated run and
revokes its generation capability. The explicit retained-SAME-generation option
and separately authorized ordinary production/N4 commands are above. A new live
generation cannot inherit its proof. No working cockpit server/browser/OpenCode/
proxy/Workflowy restart is part of this smoke.

## U3 Continuation 4: browser receipt / attended Send and control UI; N3 still owed

The existing editor now has **Arm & Send this one draft**, **Release input for
terminal approval**, **Read status (never resend)** and a distinct global delivery
receipt. Production input remains **BLOCKED: N1/N2/N3 NOT RUN**. These controls
consume the same controller's qualification, identity, ownership and acceptance
journal; they cannot enable it. History-only targets may Refine but cannot Send.
Requested/effective/persistence/consent model-effort presentation is now implemented
too. The actual N3 qualification seam and final reconciliation are still original
unfinished U3 work; no production capability is enabled by this UI.

For each qualified Send, the pane shows the exact UUID and complete intended text
and asks for the attended normal **EMPTY** official prompt / sole-input assertion.
It validates the full untrimmed original BEFORE trim (reserved `/`/`!`, terminal
controls and invalid Unicode are refused), verifies its original backup, and writes
and reads back `pane_claude_receipt_v1` BEFORE Arm/Send. The new receipt retains full
original/intended text, SHA256, target identity, binding generation, draft/target/page
revisions and delivery ID; old keys/defaults remain unchanged. Receipt storage is
bounded to4MiB serialized UTF-16 and fail-closed, not a cropped backup. No live arm
is persisted. HTML textarea itself normalizes CR to LF before script receives it;
raw programmatic CR strings are refused by the validation policy, not trimmed away.

HTTP200/pending, lost HTTP, deadline or uncertainty never clear the box or update
last-sent. No automatic Arm/Send/control POST retry, queue or new-ID workaround is
offered. Read-only state/receipt polling (12s read deadline,2s minimum/3–15s outage
backoff, one in-flight poll) survives backend/target changes and reload. Missing or
corrupt receipts/outages cannot free possible input. Pending native input releases
the short transport lock so independent Refine/browsing/inspection remains usable.

Only the exact identity/hash/revision/generation receipt with NEW record and prompt
provenance can save accepted last-sent. Clearing additionally checks **untrimmed
full equality**, DraftRevision, TargetRevision, page epoch and active submission
after the clipboard await. Edited/restored/retargeted/reloaded equal text is retained;
late acceptance never focuses the editor. Accepted status is persisted/idempotent
before applying recovery effects. Clipboard/last-sent/clear-save failures are visible;
failed clear persistence warns reload can restore already-sent text. Native API
response failure AFTER acceptance is separate, not a safely retryable delivery.

Release disarms/relinquishes input but never abandons an unresolved operation. Use
the official terminal for approvals/menus/picker, then explicitly revalidate and Arm
anew. Stop/TTL/heartbeat is not readiness. Naturally appearing modals remain a live
qualification risk, not solved by the assertion. Restore native original only
restores text, never resends. For unresolved text: inspect exact transcript/official
terminal, wait/read status or release; manual abandonment/resend needs Dan/Conductor's
explicit duplicate-warning recovery decision. No automatic abandonment route exists.

Offline Node and real isolated Chrome tests use qualified STATE/transport doubles,
never a native consent or qualification grant. Same origin/profile and one editor
remain required; save important unsaved text externally before any future authorized
reload. This is a tested increment, **not activated or complete U3**. N3 opt-in/
capability integration and final whole-unit matrices/manifest handoff remain.

Native model/effort controls are deliberately separate from Refine's provider/model
and OpenCode's thinking selection. The three candidate native IDs and five effort
values are not account/build support. Buttons require the controller's explicit
fixture-qualified `capabilities.nativeControls.model/effort` value lists for the
current binding/build, in addition to qualified native input; absent metadata is
unavailable, not permission to try. `max` carries the `capabilities.maxPersistence`
disclosure (session-only).
The N3 seam still owes supplying actual scoped qualification metadata, not a boolean
bypass or permanent disabled substitute. Current production has NONE of that proof.

Each direct `/model` or `/effort` request requires a fresh checkbox AND attended
confirmation of the USER model / PER-MODEL effort default effect. Consent is never
inferred from launch or saved as a live authorization. One closed Arm with top-level
value/consent and one Control POST share the same controller/input ownership and
lock as Send. Canonical sorted compact `{kind,persistenceConsent,value}` SHA256
matches the engine. Unsupported/absent consent is zero input. A pending/lost/dialog
control blocks new native operations globally, survives reload via additive
`pane_claude_control_receipt_v1` (256KiB UTF16 verified bound), and only GET binding
status is polled; Release never repeats/abandons it. No slash-text field or default
rollback exists. Official session-only picker remains terminal work after Release.

Requested values are labeled **not ACK**. Observed effective model/effort is separate;
missing effort says unknown, not Default. Applied/fallback needs matching request /
target / generation / hash plus NEW post-boundary correlated evidence and revision.
Prior timer/request echo cannot ACK even an idempotent value. Fallback shows actual
effective mismatch in the original target; requests affect subsequent turns only.
Cache/dialog handling is release → official terminal → revalidate/rearm, never extra
Enter or an automatic repeated command. Offline fixtures exercise the UI and exact
envelopes; native consent/default effects/control mapping remain **NOT RUN**.

## U3 Continuation 2: durable native operation engine delivered offline; UI/N3 still owed

The SAME controller now executes the closed Arm/Release/Send/Delivery/Control
state machine with a cockpit-global private journal, rather than an unqualified
validator stub. **Production capability is still held: N1/N2/N3 NOT RUN.** The
qualification predicate deliberately has no HTTP/environment/launch-metadata
boolean bypass; only isolated offline test instances replace it with process
doubles. Its actual attended qualification/enablement and the browser receipt /
confirmed-only clear / native-control presentation and N3 harness remain unfinished
U3 work. Do not call this a usable round trip or activate it. The earlier increment
descriptions below are historical checkpoints, not current claims of completion.

Production operations use the ONE fixed-argv input-stage method shared with
preflight: UTF-8 stdin/named buffer, `paste-buffer -d -p -r`, then Enter only after
rechecking native process/start/server/pane/cwd/generation, exclusive clients,
bracketed input mode, activity/control revisions and the original record boundary.
Direct controls are fixed allowlisted `/model VALUE` or `/effort VALUE`, never
arbitrary slash prose; actual top-level persistence consent is required before Arm
and again before input. Requested/effective settings remain separate. A prior value,
unchanged status timer or command echo cannot acknowledge a control. New correlated
PostModelSwitch or a changed post-boundary effective observation is required; absent
effort remains unknown. A modal/unknown state remains blocked, with no second Enter
or automatic command repeat. Real native source/control/modal mapping is unqualified.

The private default journal namespace is
`~/.local/state/opencode-companion/claude-cockpit-tests/operations`, shared across
targets, browsers and launch generations. `cockpit.lock` serializes every operation;
`active.json` points to at most one unresolved receipt; each operation's filename is
SHA256 of its opaque ID. Private 0700/0600 files contain full intended text, full
binding/generation/path/epoch/logical-prefix/eligible-record hashes, pre-input hook
watermark, revisions and stages. These are operation receipts, not a transcript
database, general logs or Git data. A single receipt is bounded to32MiB; overflow or
failed atomic persistence refuses input without cropping. No native runtime/journal
was created by this unattended assignment outside synthetic tests.

Identical same-ID requests only read their existing receipt—even after gate
revocation/restart. Changed same-ID payload/identity is409. Any unresolved delivery
or control blocks new IDs globally, including a new target/generation and the
preflight transport; Release disarms but NEVER abandons it. Browser arms are not
restored from shared state. Possible-input is durable BEFORE paste; abrupt death,
timeout, partial input and server restart preserve pending/uncertain, never grant a
new paste. Confirmation has a tested120-second deadline; late valid ORIGINAL
evidence may resolve it, with no retry/resend or abandonment endpoint.

The ONE reader's `operation_checkpoint` uses its general source/body/index bounds,
not the smoke's1000-record/8KiB prose limit. Only a unique NEW full genuine human
record extending the original main logical prefix, exact UTF-8 text AND one newer
correlated UserPromptSubmit confirms. Old identical records, queued/tool-result
rows, mixed filtered substrings, duplicate prompt provenance, HTTP200/paste ACKs,
wrong text/branch/path/epoch/generation or conflicting clients cannot confirm.
Cache restart can restore the original private witness only after configured native
store/UUID/path, device/inode and exact previously observed byte-prefix/hash proof;
equal text in a replacement file is not recovery. Acceptance persists independently
of a later native runtime error. The browser clear/recovery truth table is still the
next implementation step, not implied by this controller proof.

## U3 in progress: identity-bound Claude history Refine; native input still blocked

The first U3 increment integrates **history-only Refine**, not native Send/control.
Select a validated main history target. Alt+R uses the one reader's genuine human /
assistant prose and your existing independent Refine provider/settings. The full
untrimmed original is saved and read back before any context/provider request.
Backend, full target/main path/FileEpoch, target/draft/page revisions and selection
are frozen before awaits; identity is revalidated before provider, after inference
and after clipboard completion. File replacement or edit/restore/retarget-away-and-
back cancels application even when final draft bytes happen to match. Nothing
turns a context outage into an empty-context provider request.

**Refine without conversation context** is a visible, explicit, reload-stable native
choice (`pane_claude_no_context_v1`, default OFF). It is independent of Send and
allows deliberate contextless Refine; a failed required read never switches it ON.
Context view is exact reader text; native cache remains `—`. Native budget values
outside 5–400 KiB are refused without clamping/changing old OpenCode storage.
DraftRevision advances for typing, restore, refinement, initial draft load and
successful OpenCode clear. Native input/arm/control/delivery remains unimplemented
in this U3 increment, disabled and unqualified: **N1/N2/N3 NOT RUN**. Dan login is
resolved; no login/attendance/persistence consent is inferred. This is a partial
offline integration, **not a completed U3 or usable native cockpit**, not activated.

Checks: new `tests/claude-voice.test.cjs` and isolated real markup/CSS/Alt+R fixture
`tests/claude-voice.html` at16000ms use inert providers/synthetic record envelopes,
never actual native input or paid provider calls. Existing exact full commands below
remain the committed-byte acceptance protocol. Current source/tests and partial
receipt belong to RESULT [ap:08LOTY]; later continuation completes the SAME controller,
strict input routes, durable acceptance journal, receipt/clearing and native controls.

Continuation 1 installs the **closed operation envelopes and HTTP gates only** in
that same controller/Handler; it does not deliver the operation engine. Arm/model/
effort requires top-level `value`/`persistenceConsent` (Conductor [ap:Z2URYU]); nested
`operation` stays exactly kind/operationId/operationHash. Send arms forbid those
extra fields. Methods/unique fields/types/allowlist/exact UTF-8 hashes and 32 KiB
Arm/Release/Control versus 4 MiB Send JSON bounds are checked before any input.
Read-only delivery takes one opaque deliveryId. Even valid bodies return explicit
unqualified409; no preflight transport is exposed and no mock Arm authorizes input.
The candidate model allowlist is not account/build support evidence. Durable global
delivery, idempotent operation execution and native controls/UI remain unfinished.

## U2 read-only cockpit: history, shared previews and one held inspector

The U2 source is **delivered for Conductor acceptance, tested offline, not activated**.
`/sessions` is the same-origin right-hand stored-history page; `/` remains the only
editor. Open one editor tab and one history tab on the SAME origin/profile. Native
Send/control remain unavailable; U3 history Refine is described above. Login is resolved, N1/N2 NOT RUN; mock
browser/HTTP checks are not a native input or physical ergonomics certificate.

Browse a session by recorded workspace (unknown/mixed stays visible), choose its
main leaf explicitly when ambiguous, or view a separately labeled trace. Browsing
does not target or Inspect. Full supported prose uses safe whitespace-preserving
text, not HTML execution or a 10k crop. Inventory is paged to exhaustion with More /
Previous sessions. History starts chronologically: Load later page continues its
opaque cursor, Jump to latest deliberately exhausts later pages, and Load older
page reloads a prior checkpoint/prepends while preserving an event/pixel anchor.
New append while scrolled up retains the viewport and shows a count. A unique append
may update earlier tool status/counts through reader-owned `summaryUpdates` metadata;
no output body/snapshot is fetched to update a bar. Branch/FileEpoch/stale/unsupported
boundaries are visible and require Reload / reselect, never spliced offsets.

Viewport limits: 200 whole events / 16 MiB view-accounting (twice encoded event size
for retained exact comparison signature plus mounted text, not total browser RSS),
256 page checkpoints and 256 inventory-back checkpoints; only one inventory page
is mounted. Whole far-edge events are evicted; earlier history remains reachable by
checkpoint reload or an explicit restart/forward traversal after checkpoint eviction.
No artificial total-age/first-N exclusion, all-history tool-output cache or per-row
GET. Tools-only / 3-line default / 5-line preview density are display-only. Pages are
bounded to 8 MiB/100 events; reads time out at12s, no overlap, 3–15s transient backoff.
Known empty is0; missing/unavailable sizes show —, not invented zero or native activity.

Only explicit Use-for-target performs hello → editor-presence → metadata target →
validation/applied-or-rejected ACK. Absent editor/channel says not applied; timeout
withholds an applied claim and asks you to check the editor. No retry or second editor.
Only deliberate tool-button click POSTs Inspect: serial latest-click coalescing,
pending versus ACK-accepted highlight, visible failure/deliberate retry. Same-scope
eviction/remount reattaches exact identity without a POST; scope change clears only
the browser marker, not the held inspector. Close/another backend invalidates the
highlight. Native clicks observed before Close are also rejected when HTTP arrives
after Close (shared trusted-local observation-clock policy); a fresh click is needed.

The existing editor now owns explicit `pane_backend_v1` (OpenCode default) and
`pane_claude_target_v1` (schema1 opaque target + revalidated identity/labels).
No draft/provider/recovery key is migrated. Saved native targets are revalidated
on reload; saved binding/arm is never trusted. Claude Send remains visibly
disabled, including direct hotkey/function calls; native UUIDs never go
through OpenCode Send or provider context. Native cache is `—`, not OpenCode tokens.
Watcher reports are cached for returning to OpenCode but cannot replace native
target/context. All four Manager/manager-gpt decisions remain inlined.

TargetRevision is page-local monotonic; every explicit backend/manual/main-path
target action invalidates context, native binding/arm and in-flight target-bound
Refine before application. Draft/original/held inspector remain independent.
The existing app exposes the cancellation seam and U3 guarded reader context;
native arm/control is still pending. The receiver on same-origin `pane-target-v1` accepts
only version1 metadata: hello(clientId,requestId) -> presence(editorId,targetRevision),
then target(clientId,editorId,actionId,positive actionRevision,targetRevision,targetRef).
It validates with `/api/claude/events?targetRef=...` and sends explicit applied/rejected
ACK matching actionId/revision. Newer validation or explicit pane action wins,
including A→B→A. A request must carry the presence revision, not assume zero.
At most32 history-client watermarks/page; validation deadline12s; no automatic POST
or target retry. The history sender waits1.5s for presence and13s for the applied ACK.
Only an applied ACK may claim targeting. Multiple editors remain unsupported.
The events envelope now adds server/reader-owned `targetInfo`: store/session/main
scope/leaf/FileEpoch, UUID/title/source and null binding; the channel never supplies
labels/paths/bodies. Returned event bodies are discarded after validation.

`POST /api/claude/inspect` takes exactly schemaVersion1, backend:"claude", callRef,
fileEpoch, selectorId, positive sequence and observedAt. It accepts bounded same-
origin JSON only (32 KiB/no CORS) and validates the reader's original page/path/
record/block/call/hash witness, never browser bodies/labels or fake OpenCode IDs.
The same `/api/tool-selection`, `/api/tool-record` and compare-clear authority
dispatches by source. Close/new click during native validation or read discards
late completion. Legacy OpenCode schema/wire witnesses stay separate and intact.
Native raw strings/counts/availability come only from the reader; display options
never reserialize them. Missing is unknown and cannot be copied as a placeholder.
No native live activity is inferred from a missing result: U2 read-only native
snapshots stop routine reads; use explicit Refresh. Transient outages retain the
last labeled snapshot with bounded backoff. Read saved artifact is an explicit
separate contained view/Copy/count; it never replaces recorded-result Copy/count.
Browser fixtures use synthetic/Windows policy shapes, not native qualification.

`/tool-preview-core.js` serves the exact packaged extension pure module (0.1.12).
It is the sole string crop/Workflowy short-first preview renderer; the extension
scanner delegates to it. The reader now supplies `calls[].previewData` instead of
the arbitrary 512-byte raw prefix: schemaVersion1/status/value descriptors contain
ordered objects/arrays, literal numeric tokens, and original string code-point /
JSON-rendered lengths plus first/last128-code-point TRANSPORT edges. The core uses
those facts for the required first/last64 display and original-length sorting.
The reader never sorts, inserts ellipses or renders a preview. Native expected
names are `mcp__workflowy__node/system/...`; existing OpenCode names still work.

Projection ceilings: 64 KiB encoded descriptor per call, 2048 value nodes,
depth32, keys <=4096 UTF-8 bytes, numeric lexemes <=128 chars. Missing, duplicate
opaque payload keys, unsafe large integer precision and exceeded descriptor
bounds yield labeled unavailable previews, not arbitrary first512 substitutes.
Ordinary 200K string content retains its verb, short fields and both string edges.
The existing aggregate index-summary and whole8MiB page bounds still apply.
No full tool input/output body history is retained, and no per-row snapshot fetch
is introduced. Exact selected raw snapshots/counts/FileEpoch/witnesses are unchanged.
Preview numeric parsing is presentation-only; it is never lexical Copy authority.

Future activation remains Manager/Dan-only after full U2 acceptance: save unsaved
draft externally, idle pane-server stop/start and same-origin page reload;
separately reload extension and CodeNomad for0.1.12. No OpenCode/proxy/Workflowy
restart. N1/N2 are NOT RUN; resolved login does not qualify input or activation.

## Claude local history / U1 offline delivery

The U1 reader/controller offline deliverables are **submitted for Conductor
acceptance, tested offline, not activated**. This is not independently audited or
accepted, and does not deliver the U2 history UI or U3 voice integration.
Do not enable native Send/control. **Linux
login is resolved; do not log in again.** Dan's 2026-10-12 exact-executable receipt
[ap:9SU5A4] reports `/home/daniel347x/.local/bin/claude` 2.1.296,
`loggedIn:true`, `authMethod:claude.ai`, `apiProvider:firstParty`, Max. Earlier
logged-out checks are historical. The launcher now accepts that actual spelling
and refuses logged-in API/cloud or unknown-provider auth shapes before effects.
No native fixture, inference or N1/N2 proof was produced; Windows/synthetic test
history is not native readiness. The existing pane/editor/OpenCode route stays
unchanged. No live pane/extension/daemon was restarted or reloaded.

`claude_reader.py` is the sole JSONL/body authority; `server.py:Handler` owns the
new read APIs. Startup-only `CLAUDE_HISTORY_ROOT` defaults to
`/home/daniel347x/.claude/projects`; optional `CLAUDE_WINDOWS_HISTORY_ROOT` is
history-only. `CLAUDE_CONTROLLER_RUN` may identify an explicitly managed private
run for read-only binding telemetry. No browser request adds roots or file paths.
Changing server configuration requires a future separately authorized restart.

Schema v1 envelopes use `backend:"claude"`, opaque `storeRef`, `sessionRef`,
`scopeRef`, `leafRef`, `recordRef`, `callRef`, `targetRef`, `artifactRef` and separate
`fileEpoch`. Restart/handle eviction/file replacement requires explicit reselect.
UUID/cwd/title/source are labels, not routing handles. Endpoints:

- `GET /api/claude/sessions`: `cursor`, `storeRef`, `workspace`; whole inventory
  paging with `hasMore`/`nextCursor`, no age filter or first-100 cutoff.
- `GET /api/claude/events`: `sessionRef`+`scopeRef`, optional `leafRef`, `fileEpoch`,
  `cursor`; or `targetRef`+optional cursor, never mixed. Explicit leaves, separate
  trace labels, chronological full supported prose and bounded call summaries.
- `GET /api/claude/context`: `targetRef`, required integer `targetRevision`,
  optional `budgetBytes` (5–400 KiB, default 50 KiB). Genuine main-path prose only,
  newest-first budget, chronological labels and UTF-8-safe oldest tail.
- `GET /api/claude/artifact`: `artifactRef`, originating `callRef`, `fileEpoch`;
  contained explicit saved view, never replaces recorded-stub Copy/count.
- `GET /api/claude/binding`: orthogonal state, requested vs observed effective;
  absence is unbound/unqualified. All browser mutation/delivery routes stay disabled.

All are no-store and fixed listener-port loopback/same-origin only, with strict
query/method handling and no cross-origin OPTIONS grant. Existing CodeNomad relay
privileges do not apply to these routes. U2 `/sessions`/Inspect uses the existing
source-discriminated mailbox; the reader remains native snapshot authority.

Raw native projection preserves lexical structured input/nontext JSON (including
duplicate payload keys, huge numeric tokens, escapes and whitespace). Stored
strings decode once; ordered result blocks use exactly two newlines. Known empty
is zero; absent/unavailable is unknown, not fabricated zero. Source record read
16 MiB; combined selected input/output and prose/page body 8 MiB; pages <=100
whole events. Above-limit bodies are refused/unavailable, never full prefixes.
Fixture-validated `2.1.185` and synthetic policy shapes are distinct. Unknown
versions/blocks are diagnostics, not qualification. `savedArtifact` in synthetic
fixtures is policy evidence only, **not an observed native offload format**.

Index constants: scan 1 MiB/1000 lines per refresh (one whole bounded record may
cross scan bytes); per-file 100,000 records; aggregate 256 MiB summary-accounting
units across at most 32 resident indexes (640 bytes plus twice the UTF-8 repr size
per record; not a promise about total Python RSS); 50,000 opaque handles; inventory
4096 summaries with at most eight newly discovered files/index refreshes per page;
discovery 1000 directory entries per call; U2 preview descriptors are bounded as
documented above (the former512-byte input prefix is removed). One page has at
most eight bounded scan operations, not an all-store scan. Bodies are released
after indexing and reread only for returned prose or deliberately selected bodies.
Detected rewrite/append validates old-prefix witnesses in bounded continuations;
each referenced record hash is revalidated at open, including same-length rewrites.
Index eviction invalidates epoch refs. Metadata ancestry uses the validated prefix
and stable file signature rather than rereading all ancestors on every operation.
Oversize lines are drained to their unambiguous newline in bounded continuations;
later framed records remain reachable. Incomplete final UTF-8/JSONL waits for newline.

**Reader paging:** inventory cursors carry a scan generation
and ordinal; starting a new initial listing explicitly invalidates old scan cursors.
Returned summaries may be evicted without losing the still-authorized exact source
handle. Session paging has no age/first-N exclusion. Event `nextCursor` freezes the
snapshot leaf/direction/revision/boundary; `deltaCursor` explicitly asks for a unique
descendant extension and returns `change:"append"` plus the NEW leaf/target identity.
The old target stays pinned. Branching or epoch change requires explicit reselect;
it never guesses the newest leaf. Record keys remain stable across append. Held
call refresh can follow only its uniquely extending path, including an eventual
result; other branches cannot supply that result. Separate subagent traces show
supported prose but still cannot supply main context/native targets.

Malformed/unknown boundaries page to
exhaustion, including diagnostic-only files. Event cursors freeze both the prose
leaf and diagnostic snapshot revision; deltas expose only newly appended boundaries.
The HTTP funnel enforces the complete 8 MiB envelope, not just prose bodies.

The controller now serializes shared ownership/arm/delivery metadata under one
OS operation lock across CLI/preflight/server instances. Guards corroborate actual
native executable/cwd/exec receipt and server/socket/pane/start identity. Hook helper
entry time is captured before stdin/parse/append; sequence gaps, reordering, missing
or replaced streams fail closed. A Stop with a fresh helper sequence cannot restore
idle merely by arriving late: it needs a unique full stored end-turn record for the
current NEW human submission, beyond the operation's original main-path boundary.
Permission/unknown boundaries cannot be cleared by an older end-turn. Record lag
may resolve only that same witnessed turn; untracked submissions stay blocked.

`tools/claude-preflight.py` now delegates to the controller's bounded coordinator,
not only launch. It requires an actual attended terminal plus explicit flags, exact
UUID/private observer and one-operation empty-prompt assertions. At most three
<=2 KiB probes request <=128-token responses; no retry/queue or direct persistent
controls. The current recipe uses two probes, NEW exact full user records plus newer
prompt hashes, real Workflowy pair/effective startup values, explicit approval
release/rearm, session-only picker effort change with newer effective telemetry,
and an owned pidfd exit/dead-pane check. The picker step types no control commands
and blocks if the official terminal cannot offer a session-only choice. It does
not qualify a different persistent browser-direct path. Private evidence contains
hashes/metadata, plus an acquired sanitized field-layout fixture only when actual
records exist. The recipe withholds N2 qualification for untested spontaneous-modal
and direct-control cases, rather than pretending release or Stop solves them.

The reader's controller-only checkpoint is bounded to 1000 fresh-run records and
8 KiB per prose record; it refuses ambiguous/unsupported/mixed acceptance and checks
the original prefix/FileEpoch. A fresh missing transcript has one empty FileEpoch
in the same index until native creates it; the program never creates/repairs JSONL.
An explicit installed version may be examined as **qualification-candidate** evidence
only in this opt-in seam. That does not change fixture-supported history/context
versions or qualify production input. Acquired fixtures are sanitized projections,
not original bytes or giant/branch/offload proof.

**Offline reconciliation:** required reader/raw/index/branch/artifact, read API and
native scaffold rows are mapped to source and assertions in RESULT [ap:ZY8FZL].
Continuation 5 adds routing-level type/duplicate matrices, orphan/missing/unsupported
trace and source-outage/special-file cases, a transcript symlink swap inside open,
real HTTP artifact/call/epoch/cursor witnesses, exact 32 KiB stream consumption,
100-event continuation and launch-metadata/helper failures. Wrong parent types can
no longer become root ancestry; invalid text is diagnosed even when its origin
excludes context. A statusLine without effort now reports **unknown**, not a stale
prior value; malformed effective settings invalidate input authority. Opaque tool
payload duplicates remain lexical. Executable predecessor and restored-defect tests
verify these guards. Existing real 16/8/4 MiB tests are retained, not reinvented.

**Remaining native qualification:** actual client tool discovery/Workflowy pair,
Manager/UUID/path/process/generation, full accepted multiline input, effective
startup/picker controls, approval/rearm, spontaneous-modal and no-shell exit are
N1/N2 **NOT RUN** without an actual attendee and original opt-in conditions.
Unknown real hook/status/prompt/picker/offload shapes remain qualification
dependencies, not facts established by mocks. Requested flags/help are not native
success evidence. Persistent direct-control consent remains separate. A synthetic
coordinator run does not qualify native input; U3/N3 must still gate production.

Continuation 4 now tests actual (unscaled) 16 MiB source records and 8 MiB combined
snapshots, prose/page/envelope/artifact boundaries and one-byte overflow; artifact
symlink replacement inside the actual open; separate fork/session/agent reused
IDs; source framing; supported provenance exclusions; and real HTTP branch/epoch
eviction. Hook input/transport acceptance is tested at 4 MiB and overflow. Invalid
nonobject/duplicate telemetry fails closed; raw JSONL opaque duplicates remain
preserved. These tests substantially reduce that remaining matrix, but are not a
claim that every native source shape or live gate was qualified. Continuation 5
reconciles the required offline rows; native source-format qualification stays open.

`claude_controller.py` owns native launch/helper/telemetry/tmux transport, using
fixed argv, stdin/named buffers, explicit Enter and no fallback shell. Secondary
`manager-sessions/claude/start-manager-wsl.sh` delegates to it. Private state lives
only beneath `~/.local/state/opencode-companion/claude-cockpit-tests`, with 0700
directories/0600 metadata. The authorized launch alone consumes the daemon token
opaquely into transient private MCP config; tests use no real auth/tokens. Existing
Windows launcher/runtime and Manager agent body remain byte-identical. Production
input stays disabled regardless of offline tests. Stop is only idle-candidate;
actual owner observation/one-shot empty-prompt assertion is required, not inferred.

### What a managed launch installs (and does not)

Nothing is installed globally. For this one owned launch, the controller strips
front matter from the unchanged Manager prompt, appends the WSL runtime override,
and supplies it through the supported public `--append-system-prompt` argv flag.
Private launch-local MCP config connects only the existing Windows Workflowy daemon
at the fixed WSL-reachable URL; strict MCP config is used. Private settings install
generation-tagged hook/statusLine helpers for identity, activity and effective
settings, not an empty-editor sensor. No OpenCode restart, global Claude settings
copy, token transfer, Windows launcher rewrite or provider/plugin installation.

Native names under server key `workflowy` are expected to be
`mcp__workflowy__node/anchor/beacon/glimpse/lightning_rod/slice_group/tag/system`,
not doubled `workflowy_*` names. Keep the published `{verb,params}` envelopes and
use `describe` for nested operation payloads. Preflight requests and validates the
exact native `system` ping envelope/result, recording stored hashes and byte counts.
Current evidence is daemon-registration source plus offline native-shaped fixtures,
**not an actual native-client tools/list or subscription MCP call**. Safe 2.1.296
`mcp --help` exposes configured-server management/health, not a tool-catalog-only
command; no inferred client qualification or inference was run without an attendee.
N1 must supply the actual native tool/result receipt. Daemon reachability is not
browser/tab/cache readiness; no daemon restart/refresh loop is a remedy.

A100 SSH, native worker definitions/seat/Conductor adapters, and OpenCode-only
`context_status`/output-stub/fetch-timeout plugins are **not installed or qualified**.
Native Agent/Task is not the OpenCode cast; `oc.sh` still runs OpenCode jobs. Linux
auth alone proves none of those capabilities, native model/effort availability,
managed paste, modal handling or usable cockpit activation. Persistent direct
controls still require separate consent.

Readiness research [ap:EKODQX]/[ap:7DAM9Q] is optional, PROPOSED, not this contract.
Its old logged-out observation is superseded. No unattended runner, global install,
new header-helper production file or stricter acceptance profile was adopted here.
The existing launcher consumes the token opaquely into a restrictive transient file
and deletes it; a headersHelper alternative/owner ACL/topology policy is separate.
Current launch-local environment still requests 250000 MCP output tokens, 1h MCP
tool timeout, 60s startup and disables auto-compaction. Those candidate choices are
**not** proof of whole output, a short idle deadline, or measured native context.
Use native `/context` and deliberate checkpoints; the OpenCode tool cannot measure
a Claude UUID. Native retention/compaction and remembered context are different.
Read saved results with paging; irreversible excerpts cannot be reconstructed.
Consequential tests should log stdout/stderr to authorized files first and report
real exits/hashes; do not rely on increased output limits or transport success.
This unit's offline full-suite logs do that. A changed context/timeout/header policy
or unattended completion certification needs its own qualification, not a hidden
claim of parity. Preserve the existing OpenCode route.

Focused offline checks (from companion root):
`python3 -m unittest discover -s transcription-pane/tests -p 'test_claude_*.py' -v`
and `python3 -m unittest discover -s ../manager-sessions/claude/tests -p 'test_*.py' -v`.
The ordinary fast/full preservation commands below remain unchanged. Test doubles
are not actual native evidence. Future Manager/Dan-only activation: save unsaved
draft externally, wait for no Send/Refine/control/pending delivery, stop/start pane
server via `start.sh`, reload the same `http://127.0.0.1:9911` profile/origin. No
OpenCode/proxy/Workflowy restart; do not treat offline U1 as a usable native cockpit.

Dan's dictation pane, beside CodeNomad in a Chrome **split view** (right-click the CodeNomad tab → New split
view → open `http://127.0.0.1:9911` on the other side). He works only in this pane:

1. **Dictate** into the box. Wispr Flow does the listening and types into whatever box has focus, so the pane
   needs no microphone.
2. **✨ Refine** (Alt+R) cleans the selection, or everything, with a frontier model, using the open
   conversation as context.
3. **📤 Send** (Ctrl+Enter · Ctrl+Alt+Shift+Enter · Shift+F11 · F4) posts it to the OpenCode session, and
   CodeNomad shows it. Nothing is typed into CodeNomad.

## Which session

The **CodeNomad Session Watcher** extension (`../chrome-extension/codenomad-session-watcher/`) reports which
session CodeNomad has open; the pane follows it (green). Pick a session by hand from the dropdown to pin it
(amber). If the watcher goes quiet for 45 s, the pane keeps the last known session and shows it red, and Send
asks first. A session whose agent isn't `manager` also asks first.

## Persistent selected-tool inspector

With CodeNomad Session Watcher **0.1.11**, click a CodeNomad tool header/argument preview to inspect it;
the separate **Toggle** keeps native expand/collapse independent. Right-side **In / Out** labels also show
raw stored snapshot sizes for unselected rows.
The pane shows the latest deliberately selected call while CodeNomad's live history stays visible. Full
available stored input is above output, with two independent scrollers and a movable internal divider.
Drag the separators, or focus one and use Up/Down (5% steps), Home/End. The outer separator shares height with
dictation; **collapse** frees space without losing the call, **close** clears it. On small windows the page can
scroll rather than squash dictation or the reading regions to nothing. No incoming selection steals focus.

Raw OpenCode V2 results are stored in `state.content`, not CodeNomad's normalized `state.output` field.
The reader preserves text blocks in order as plain text, retains non-text blocks as readable JSON,
distinguishes empty content from unavailable output, and uses legacy `output` only when `content` is absent.
Browser-reader updates activate with a pane page reload; they do not require a server or extension restart.

New calls, native row remounts, virtual scrolling, completion, heartbeats and followed/manual session changes
do **not** close or retarget it. Only another deliberate Inspect click replaces the held identity. It retains
origin, workspace/instance, session, message and part IDs separately from Send's target. Inspection never
changes model/thinking, transcript/draft/originals, Refine prompts or conversation context. Send/Refine hotkeys
are suppressed while focus is in the inspector or its outer divider: return to dictation for hotkeys, or
use the deliberate Refine/Send buttons. **Pretty JSON** is independent for input/output and defaults ON
after each page reload; preferences are page-local and survive new selections. OFF shows the exact held raw
text. **copy raw input/output** always copies that original snapshot, not display formatting (even while a
text selection defers repaint). Manual browser selection/copy uses the displayed text.

Input/output also have independent **Readable text** checkboxes, default OFF after reload and enabled only
while that region's **Pretty JSON** is ON. Clear multiline/tabbed JSON string **values** become bordered,
lightly shaded, pre-wrapped plain-text document blocks at any nesting depth, with array indexes shown.
All keys, structure, duplicate keys, ordinary scalars, numeric lexemes and exact trailing prose remain;
keys/simple strings are not decoded. Exactly one string layer is decoded: an intentional literal `\\n` after
decoding stays literal. The caption visibly says **reading view (not JSON)**. No Markdown/HTML execution;
raw snapshots/Copy never change. Toggling either option restores pretty/raw without fetching or retargeting.

Independent **Word wrap** checkboxes default ON after page reload and retain their choices across selections,
collapse/close and refresh within that page. OFF preserves physical line breaks/tabs, disables soft wrapping
and provides a horizontal scrollbar **inside that input/output reader**, for raw, Pretty JSON and Readable
text blocks alike. The other reader's wrapping/scrolling/divider is untouched. Native labeled checkboxes work
with Tab/Space; focused readers support keyboard scrolling. Wrap changes are CSS-only, without reparsing,
repainting or disturbing selected text/raw Copy. At split-view widths ≤440px, the inspector has a 450px
minimum height so wrapped controls leave reading space; the page may scroll vertically, never horizontally
because of unwrapped payloads. Preferences are page-local, not saved to browser storage.

Only complete valid JSON is formatted, preserving number/string/key tokens, escapes and duplicate keys:
large integers, negative zero and exponents are never parse/stringify-rounded for display. A valid leading
object/array followed by non-JSON prose can also be formatted, with its suffix unchanged. Invalid/truncated
input, middle/trailing JSON and ambiguous concatenated JSON/delimiters stay raw. Tool strings remain literal
text, including input fragments; structured values use their server-response JSON representation, with
wire lexemes retained before browser numeric coercion. This cannot recover syntax/precision already lost
upstream before the snapshot, or any saved guard stub.

Formatting work is bounded to 1 Mi UTF-16 code units, 128 nested containers and 100,000 tokens per region,
and the combined rendered input/output remains within 8 MiB UTF-8 in any pretty/readable/raw combination. Above a
format/expansion bound, the entire original text remains readable/copyable and the label says
**raw (format limit)**; there is no cosmetic crop or failed raw read. Views are computed once per fetched
snapshot, not on every toggle/poll repaint. Formatting is safe plain text only and changes no stored data,
identity, selection/polling, Send/Refine target, draft, context or recovery behavior. Readable text additionally
limits document blocks to 2,000 per region; a reading limit leaves complete ordinary Pretty JSON with an
explicit label. Invalid/unrecognised JSON stays raw. Unchanged views do not rebuild their DOM blocks.

### Size definition shared with CodeNomad

Loaded captions say **Input stored (X KiB)** / **Output stored (Y KiB)**; **KiB = 1024 UTF-8 bytes** of the
exact raw Copy snapshot, before either display option. A known empty value is zero; missing/loading/oversize
data never becomes a fabricated zero. String values use their decoded stored text. Structured input/non-text
blocks retain original backend wire JSON tokens and whitespace before numeric coercion or Python float
reserialization. V2 text blocks keep order with two-newline separators; non-text blocks count their complete
wire JSON, including encoded image data. Error headings/separators count as raw Copy sees them. These are
stored snapshot sizes, not tokens, original binary/file sizes, or proof of provider context consumption.
Saved guard stubs count only their retained stub, not a lost pre-guard original; the caption tooltip explains.

Row and heading size labels use a readable **15px baseline** and a continuous log-ish gray-to-red foreground:
`log1p(bytes / 16384) / log1p(64)`, capped at **1 MiB / 1024 KiB**. Known zero is neutral gray; missing/loading
remains distinct, not zero. From **256 KiB to 1 MiB**, numeric labels increase smoothly to **19px** (3pt extra),
then stop growing. Pane dark gray/red endpoints are `#a6adb9`/`#ff8080`, with ≥4.5:1 contrast on its panel;
CodeNomad also has a contrast-tested light palette. No animation; forced-colors uses system text. Exact KiB
numbers stay visible and color is supplementary. The same browser helper applies emphasis to existing byte
counts without changing snapshot serialization, association, request/cache bounds or backend machinery.

One shared `../chrome-extension/codenomad-session-watcher/tool-record-text.js` defines snapshots/counting
for both surfaces and is served by the Pane at `/tool-record-text.js`. CodeNomad row reads reuse the bounded
preview message cache (three concurrent, at most one per live visible message every two seconds), never
per-row/session-history requests. Terminal reads stop; rows remount/reuse with scoped identity and stale
responses cannot relabel another record. Cache limits and unavailable counts are documented in the extension
README; message/part over-limit records show **—** rather than inferred DOM-preview sizes.

The independent `/api/tool-selection` mailbox is memory-only and epoch/revision ordered, separate from
`/api/active-session`. Compare-and-clear and stale-response checks prevent old clicks/reads or unrelated
heartbeats from reopening a closed call. The extension supplies metadata only, not tool bodies: it checks
the local CodeNomad workspace/proxy and reads its authenticated same-origin session/message once per click.
The pane server validates immutable session creation time/location, message creation time, unique tool part,
tool name/call ID against its **fixed local OpenCode service**, with auth held server-side. Unsupported/remote,
missing or mismatched records fail visibly; there is no arbitrary URL router or password in browser code.
This is record association for the current shared-local-service, single-CodeNomad-tab/single-pane workflow,
not generalized remote routing or proof against deliberately cloned record identities.

Only the selected message is fetched, one in-flight read at a time, with timeout and 2 s live throttling,
3–15 s transient-failure backoff and stale-generation rejection. Terminal state/message completion stops
regular record fetching; **refresh** rereads it. Missing/mismatch/oversize errors stop automatic reads; transient
backend outages can recover on retry. If source preparation failed, click Inspect again to recheck CodeNomad.
The shell, divider, unchanged text and scroll positions stay mounted; active text selections defer repaint,
and output never auto-scrolls to the end. An unavailable call shows an error and labeled last snapshot when
one exists, never a substitute call. Tool text is untrusted and rendered as safe plain text/pretty JSON only.

Native inline 10,000-character caps do not crop this stored-record view; upstream saved guard stubs remain the
available result, not recoverable originals. Streaming input is explicitly a **not-final fragment**; final
empty/falsy/string values, running output, error and missing output remain distinct. Response reads are bounded
to 16 MiB, selected parts to 8 MiB UTF-8, and pretty-rendered input/output to 8 MiB combined. Oversize is refused,
never silently cropped. Only one selected snapshot is retained; no pins, durable history or all-history polling.
A pane reload can reread the server's current selection (scroll/collapse state is page-local); server restart
loses the mailbox, and an already-open pane labels any last snapshot until another deliberate Inspect click.

**Activate:** reload the unpacked extension in `chrome://extensions`, reload CodeNomad, then (when no
Send/Refine is in flight):

    bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/transcription-pane/start.sh stop
    bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/transcription-pane/start.sh

Reload `http://127.0.0.1:9911`. No OpenCode/proxy restart is needed. These activation/live-browser steps have
not been performed by the implementation job; isolated fixtures are not a live CodeNomad confirmation.

For **Readable text and raw snapshot sizes**, activate extension **0.1.10** with extension + CodeNomad reload,
then **stop/start the Pane server when no Send/Refine is in flight**, and reload the Pane page. Server code now
preserves the validated backend wire part once (without duplicating its body) and serves the shared helper.
No OpenCode/proxy restart. The older Pretty JSON-only update needed only a Pane page reload.

For **Word wrap and size emphasis (0.1.11)**, reload the unpacked extension, CodeNomad and the Pane page.
The 0.1.10 inspector server/shared-helper route must already be installed; if active, **no Pane server restart
is required**. Only browser assets changed in this follow-up. Save any unsaved dictation externally before reload.

## CodeNomad thinking level on Send

With watcher **0.1.7** and CodeNomad **0.20.1 English UI**, select the thinking level in CodeNomad, let it
settle, then use this pane's normal **Send**. A fresh (under 45 s), same-session, same-provider/model report
is validated against OpenCode's catalog for that session's location. The pane server awaits the native
model switch and verifies the acknowledged level **before** submitting the text. Provider/model do not
change. Explicit Default removes the variant (provider/model default); an unavailable selector is not Default.

The Send status says `thinking xhigh`, `thinking medium`, `thinking Default`, or why thinking stayed unchanged.
Manual targets, stale reports and unknown/missing selectors preserve the session's existing level.
Queued Send **never applies the selector**, matching CodeNomad's queue semantics; its confirmation/status
say so. This does not change the level of the ongoing generation or add deferred level-switch machinery.

If an applicable selection is unsupported, mismatched, changed during Send, expired, or cannot be switched,
Send fails visibly, keeps the transcript, and does **not** submit a prompt at a different level. Check the
target/selector and retry. An acknowledged switch can remain in effect if a later recheck/prompt fails;
there is no speculative rollback. Existing Refine models/settings, target warnings and Send shortcuts remain.

The relay is memory-only, ordered, and single-latest-tab: use one CodeNomad tab. Selection observation
normally takes 120 ms plus the pane's 700 ms poll. Changed revisions are refused rather than silently reused.
The server serializes pane Sends and rechecks target/model/busy state; OpenCode has no atomic switch-and-prompt
API, so simultaneous changes from another client cannot be transactionally excluded. Avoid changing
models/targets in another client during Send. Nothing edits CodeNomad's installed npm files or the payload proxy.

## Refine

Ported from the TypingMind widget (`deepgram-typingmind-extension.js`, the "Transcription Control" widget):
the four editable prompt parts with their anti-injection order (`static/refine-defaults.js`, copied verbatim by
`tools/extract_refine_defaults.py`), the dictionary protect-list, Anthropic / OpenRouter / DeepInfra, thinking
levels, retry, cancel and +30 s. Settings use the **same localStorage key names** as the widget, so they import
1:1 (⚙ → Import settings; the panel shows the one-line console snippet to run in TypingMind).

What changed: the **context** is read from OpenCode instead of hand-copied into ten slots: the newest messages
first, up to a budget (default 50 KB), Dan's messages and the assistant's prose only. **Tool calls are never
included**: Anthropic flags tool inputs sent back inside a user message.

The `cache` row shows the last assistant turn's tokens and cache reads, straight from OpenCode's records.

### Long inputs and Refine completion safety

Refine now **requires a complete provider response before replacing any text**: Anthropic `stop_reason=end_turn`,
OpenRouter/DeepInfra `finish_reason=stop`. Limit stops (`max_tokens`/`length`), incomplete/cancelled/refusal/tool
responses, empty output, and missing/unknown completion statuses fail visibly with the original intact. These
semantic failures are **not automatically retried** (they are not network errors). All Anthropic text blocks are
concatenated in order; thinking is not treated as transcription. A provider can still omit material while claiming
a normal stop: completion status is not proof of semantic fidelity. Keep/check the recovered original.

**Output cap** is model-specific: **Anthropic direct `claude-opus-5-5` defaults to its supported 128,000 tokens**
(Manager verified 1,000,000 context / 128,000 output in the live catalogue). Medium adaptive thinking is unchanged.
Its input accepts 1024–128000, not the former artificial 65536 ceiling. Other providers/models keep the existing
8192 default / 65536 editable ceiling; no inference that aliases/routed models support the same allowance.
An **explicit saved override is preserved**, even an old 8192 value. Click **Use model default** to remove it;
changing provider/model updates the displayed default and allowed maximum, not the override. An override outside
the newly selected model's allowed range fails visibly, never silently clamps or changes the model.

The cap is a maximum, not a request to generate that many tokens; actual generated tokens cost money. It is not
guaranteed usable text: adaptive Claude/OpenRouter/DeepInfra reasoning can share it. For
older fixed-budget Claude thinking, the selected text allowance is added to the existing thinking budget
(4096/10240/20480). Providers may reject unsupported budgets; that preserves the original. There is no automatic
limit-escalation/retry/continuation spending. Rejected/incomplete provider output can still incur a charge.

**Anthropic direct now requests `stream: true` internally**, including older Claude models. SSE is buffered in
memory, **never streamed into the box or result clipboard**. Only a completed message with closed content blocks,
final `stop_reason=end_turn`, cumulative usage, terminal `message_stop`, and clean stream end can replace input.
The parser handles UTF-8 split boundaries, LF/CRLF/CR framing, multi-line data, comments/pings, and multiple indexed
text blocks; thinking/signatures/citations are not transcription text. It merges usage by overwriting cumulative
counters, not summing them, for the existing cost estimate. Unknown future event names are ignored; unsupported
content/deltas, malformed known events, refusals/tools, stream errors, read failure, EOF without completion,
max_tokens, empty output, or cancel/timeout leave the original intact. A started stream failure is not automatically
retried or continued. HTTP pre-stream/network retry behavior remains as before. OpenRouter/DeepInfra remain JSON
completion calls with their existing finish checks, not Anthropic SSE.

Cancel / **+30s** remain active during stream reads. The existing two-minute deadline still applies; extend it for
slow/long generations or a timeout will safely retain the original. Native limits can still be exhausted and the
provider can still reject unsupported allowances. No automatic chunking, continuation or extra paid requests.
Protocol references: [Anthropic streaming](https://docs.anthropic.com/en/api/messages-streaming), and the official
`anthropics/anthropic-sdk-typescript` `src/core/streaming.ts`, `src/lib/MessageStream.ts`, and
`src/resources/messages/messages.ts` (SSE events, block deltas, cumulative usage and terminal message_stop).

Conversation **context remains separately budgeted** (default 50 KB, newest user/assistant prose only, no tools).
Its partial oldest block is cropped by UTF-8 bytes without splitting code points. The transcription target is
never cropped to that budget: a selection is sent whole, or the entire box if no selection.

### Recovery (not just the clipboard)

**↩ originals** opens full, read-only previews and restores recent originals into the box. Before each Refine
request and Send submission, the full **untrimmed box** is saved and read back from browser-local storage. This
also preserves unselected text when refining a selection. Clipboard before/after remains supplemental; denied
clipboard access is shown, but does not jeopardize recovery. Restoring over a nonempty box first saves that box
too. Restore is disabled operationally while Send/Refine runs. Draft storage failures are visible.

History retains **up to 10 distinct originals / 2 MiB of serialized UTF-16 data**, whichever is smaller, newest
first. Re-saving identical text promotes it without a duplicate. Oldest entries are evicted only by a successful
atomic storage write. Quota, unavailable/corrupt storage, failed verification, or a single original too large for
the recovery bound **blocks Refine/Send before the request**, with text unchanged; no prefix/tail-only backup.
Save an oversized original externally and work in smaller pieces. Settings/API keys are not copied into history.

This is browser-profile/origin-local recovery, **not an archive or server backup**: `localhost:9911` and
`127.0.0.1:9911` have separate storage, browser-data clearing/private-mode shutdown can remove it, and repeated
work evicts older entries. Use one pane tab; concurrent tabs are not a transactional archive. Copy/export important
brain dumps to a file. Unsaved dictation before any Refine/Send still depends on the ordinary debounced draft save.
No earlier lost originals can be reconstructed by this update.

### Send integrity and evidence boundaries

The textarea has no `maxlength`. Send intentionally trims **boundary whitespace only**; internal newlines,
Unicode and the entire body/tail pass via `JSON.stringify` to `/api/send`, server `Content-Length` read, and the
OpenCode JSON text prompt. The old `/oc/api/session/:id/prompt` proxy forwards the entire raw body too. Neither
pane route imposes a character limit or slices text. Offline tests exercise 25K/200K ASCII and long Unicode,
both the app and actual ephemeral HTTP pane handler → stub upstream, including queued Send and legacy proxy.

Version-matched **OpenCode 2.0.24 source review** (not a live provider proof): `server/src/handlers/session.ts`
forwards `ctx.payload.text`; protocol/schema prompt input is `Schema.String` with no length cap; `SessionPrompt.prepare`
clones the full text through the prompt hook; durable inbox/projector retain the payload; runner `to-llm-message.ts`
uses `Message.text(message.text)` without slicing. OpenAI Responses lowering (`ai/src/protocols/open-responses.ts`)
also uses `input_text: part.text` whole. Its optional provider `truncation=auto` setting is a separate history-drop
feature, not selected by the pane's text-only prompt; this review is not proof of all existing provider settings.
`model-request.ts` fits the **output** allowance to context room
(catalog output, capped at 256K; fallback 32K, floor 1024), not a crop of user text. With automatic compaction off,
source refuses automatic/overflow compaction; provider context overflow is an error, not intentional silent input
cropping. Manual compaction/history boundaries and third-party hooks are separate mechanisms. Framework dependency
body limits and all downstream provider adapters were not runtime-tested here; no live prompts were submitted.

A Refine limit stop previously could silently replace the original; that is a confirmed code defect, **not proof
of the cause of any particular missing brain dump** without its original/provider response. CodeNomad rendering
clipping, stored-message integrity, model context windows, and explicit saved tool-output stubs are distinct.
These tests prove the offline pane transport, not what a dictation tool typed or a provider saw in a past incident.

**Activate this safety update:** reload the pane page after saving any unsaved text externally. Only static assets
changed; no pane/OpenCode/proxy server restart or extension reload is required for these changes.

## Running it

    bash transcription-pane/start.sh            # start (WSL, 127.0.0.1:9911)
    bash transcription-pane/start.sh stop|status

`server.py` serves the page, proxies `/oc/*` to the OpenCode service with its Basic auth (the password never
reaches the page; base URL and password come from `scripts/oc_client.py`), and relays the watcher's reports
(`/api/active-session`).
Normal Send goes through pane-only `/api/send`, which performs the guarded thinking bridge and then submits
OpenCode's text prompt. The watcher origin is restricted to the two loopback CodeNomad URLs; the Send bridge
accepts same-origin pane JSON only and does not expose a general browser-control interface or credentials.

**Activate this bridge after an update:** reload the unpacked extension in `chrome://extensions`, reload
CodeNomad, stop/start the pane server using the commands above, and reload the pane. No OpenCode/proxy restart
is needed. Do not restart the pane server while a Send/Refine request is in flight.

Documentation lives in Workflowy (🐫 CodeNomad DEPLOYMENT AND USAGE INSTRUCTIONS Dock).

## Checks

New history checks: `node --test transcription-pane/tests/claude-sessions.test.cjs`
and isolated `tests/claude-sessions.html` at16000ms virtual time. The real-DOM fixture
loads actual history HTML/CSS/scripts with mocked transport; require process exit0,
`data-test-passed="true"` and zero failed checks. It covers safe complete >200K prose,
shared preview/counts, density/filter, keyed mount/pixel anchor/append/Jump latest,
ACK highlighting/Close, absent editor/target ACK and420px layout. Node/actual ephemeral
HTTP also connect production history → Handler → one mailbox → reader → existing
inspector with exact raw Copy/counts, plus actual sender/receiver channel owners.
Named wrong-adapter/guard mutations must fail real assertions, not just import errors.
Use unique ignored `tmp/chrome-cockpit-U2-*` profiles, never Dan's profile/live9911/9899.

    node --test transcription-pane/tests/*.test.cjs   # from the repository root; no browser or server needed
    scratch=$(mktemp -d /tmp/opencode/cockpit-offline.XXXXXX)
    mkdir -p tmp/u2-sol61  # legacy inspector fixture scratch root (ignored)
    HOME="$scratch" python3 -m unittest discover -s transcription-pane/tests -p 'test_*.py' -v

Use a fresh offline HOME so default private locks/journals/published-run pointers
cannot overlap a running native cockpit. Controller fixtures additionally inject
per-test journal directories. The legacy inspector scratch directory above is not
native state; it is needed by its existing fixture, not by the product.

Python tests mock OpenCode or use ephemeral loopback HTTP stub servers; no live prompts, credentials or paid calls
are involved. Node tests run offline VM/DOM doubles, not a live browser. Provider safety tests cover limit/incomplete/
refusal/empty/missing statuses, cancellation, full-original retention with denied clipboard and quota failures,
multi-block/normal output, model-specific budgets/explicit overrides, recovery restore/eviction, and Send
text/target/queue/thinking regressions. Anthropic stream fixtures cover output beyond both former caps (70,000 mock
output tokens / over 420K characters), split Unicode/SSE framing, errors/EOF/malformed streams, cumulative usage,
terminal completion, cancellation/pending reads/+30s, and no partial input or result-clipboard replacement.
The extension's `tests/watcher.html` checks the installed-version selector structure in isolated headless Chrome.

Inspector checks: `tests/tool-inspector.test.cjs` covers independent state, last-click/close/stale responses,
streaming/terminal/error, full Unicode/falsy/empty/stub data, safe rendering, text selection/scroll/resize/copy,
shortcuts and memory limits. `tests/test_tool_inspector.py` adds mailbox and ephemeral authenticated HTTP tests
for origins/schema/CORS, fixed-backend association, ordering/close/heartbeat, missing/offline/oversize records
and concurrent reads. `tests/tool-inspector.html` runs the real pane markup/CSS/inspector plus real shortcut
wiring with mocked transport and inert Send/Refine spies: use isolated headless Chrome with
`--allow-file-access-from-files --virtual-time-budget=16000 --dump-dom` on its file URL; require
`data-test-passed="true"`. It checks narrow/wide layout, dividers, scrollers/text selection, focus, copy,
shortcuts, collapse/close and terminal polling. Real pointer capture is VM-tested; physical drag ergonomics,
real authenticated association and live remount/virtual-scroll/session-switch behavior still need Dan's check.
JSON tests also cover exact raw OFF/copy, independent defaults/selection changes, numeric/string lexeme
fidelity including structured wire values, mixed-prefix suffix preservation, invalid/ambiguous input,
format/expansion bounds, selected-text repaint deferral and a deterministic nested JSON corpus. Browser
fixtures exercise the actual labeled controls and narrow/wide layout with mocked requests; physical keyboard
activation and real tool formatting/copy remain live checks.
Readable/size regressions additionally cover nested documents/tabs, one-layer backslash literals, keys vs values,
array indexes, duplicate keys/numeric/suffix fidelity, exact raw Copy and UTF-8 byte captions across toggles,
safe document DOM, selected-text repaint deferral, reading limits and narrow split-view controls. Python HTTP
fixtures prove exact backend part-wire forwarding and the fixed shared-script route without real credentials.
