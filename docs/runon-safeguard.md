# Workflowy run-on detection and spacing repair

> Destination 2 source contract against locked `common-base-r22` (Unit 3 U3-P18, Unit 4 U4-P15/O21, LOCK `[ap:2D2Q2D]` / Desk D-899 rev 1); live loaded-plugin / Manager-notice proof waits on C7 activation.

`plugins/runon-safeguard.ts` keeps the write-text tap and optional ordinary GPT-6.1 Sol repair. It is not a state monitor. It inspects the text of one OpenCode Workflowy write, may insert missing ASCII spaces through the validator, records the result, and lets the write proceed even when repair or alerting fails.

The tap and cleanup switches remain `TAP_ENABLED` and `CLEANUP_ENABLED` in the plugin. The detector is the one stateless `scripts/runon_detector.py`; its vocabulary is the tracked `config/runon-vocabulary.json`, not a provisioned writable asset.

Contracts: Unit 3 [ap:FWA0FU], Unit 4 [ap:H3D8XE] and Database Design [ap:CQBBJZ].

## One hook, one write

The Effect-native `execute.before` hook receives OpenCode's exact `sessionID`, `messageID`, call id, tool and parsed input. Direct and nested tool calls keep their own ids. The hook selects new text in `workflowy_node` and `workflowy_anchor` calls:

| Write | Text eligible for detection |
|---|---|
| Point capture and node etch | Supplied names and notes, recursively. |
| Node edit | New name, whole replacement note, replacement values in edits. |
| Note append/prepend | Added text only. |
| Dock create/update | Supplied topic/name and description/note. |
| Point extraction | Newly supplied names, not the copied source note. |

Exact searches, old text, routing fields, handles, tags, ranges, separators and invocation identity are not repair targets. File arguments are inspected through their contents; an accepted replacement changes the invocation input, never the source file. Unavailable input is a named coverage gap, not permission to block the original write.

The model attributed to the detection is read once from OpenCode's assistant message named by `messageID`. A failed read is `not known`, not a guess from a preceding request or a session-name cache.

## Detection and repair

Detection protects code, keys and technical atoms while scoring eligible prose, including YAML scalar values. `glue` and `short join` are detector output classes, not a claim that every uninterrupted word is wrong.

With cleanup enabled, one Sol request per flagged field returns the whole field. The detector's full-field validation accepts only ASCII-space insertions that preserve every original non-space character, existing whitespace and protected atom. A changed character, wrapper or lost newline rejects that repair; the original field passes through.

Repair uses the proxy's declared OpenAI route, carrying the hooked `sessionID` as the exchange's session. R11 records the actual forwarded request and account at the act. Its existing 900-second transport bound means only **this repair failed**; it decides no session, program, message or delivery state and adds no waiting subsystem.

The detector and alert child run through the bundle's shared `runScopedJSON`: a process group with an interruption finalizer that sends `SIGKILL` to the group and awaits reap. Session interrupt/close, sibling failure or Location unload interrupts the hook fiber and aborts its repair request. There is no separate local child deadline.

## Capture and notification

After repair returns, `execute.before` runs `oc.sh runon_alert --parent [ap:ELHX6D] [--key <call_id>]` through `plugins/index.ts`'s `runScopedJSON`, recording original hits, the model read, each per-field `hits[].repair` outcome, and the closed top-level `repair_status` (`repaired`, `refused`, `failed`, `none`) beneath [ap:ELHX6D]. On mixed fields, worst-case severity dominates (`failed` > `refused` > `repaired` > `none`, with valid unchanged fields and disabled cleanup reporting `none`) so a partial failure or validator rejection never reports `repaired`. It does not try to reconstruct the original from an after-hook.

Under the locked O21 route (Desk D-899 rev 1, LOCK `[ap:2D2Q2D]`), `plugins/runon-safeguard.ts` forwards the hooked `event.sessionID` as `OPENCODE_SESSION_ID` in a clean single-identity child environment (`opencodeSessionEnv` strips `CC_CONTEXT_*`, `AGY_CONTEXT_*`, and any inherited `OPENCODE_SESSION_ID`) and forwards the native `call_id` (`event.id ?? event.callID`) as `--key`. `oc_runon_alert._resolve_writer` admits only existing I-3 calling sessions (`identity.session_identity` + `check_caller`) and kernel-attested `job:oc-upgrade-watch`; `job:opencode`, `SO_PEERCRED`, and `opencode-server` remain barred. **Tolerated (Design §6.5 same-user limit):** deliberate same-user forging of `OPENCODE_SESSION_ID` in a process environment stays outside the same-user trust boundary.

Subject and writer are separate facts: `oc_runon_alert` reads `Room.session(subject_session, live=False).close_requested_at` immediately before Workflowy capture and again immediately before `Mail.send`. A closed subject skips late side effects cleanly; a missing, unrowed, or unreadable subject refuses loudly rather than treating unknown as open.

Dan's filter stays:

- Short joins alone are recorded without a Manager notice.
- Glue, an unclassified hit or a `TEST` label requests a notice.
- With `--no-notify`, capture still follows the supplied request (and still honors the pre-capture subject close fence).

The notice is direct keyed `Mail.send` to `role:primary`, key `runon:‹caller›:‹K›` when `--key K` is supplied (using the attested sender and forwarded `call_id`). Room's message row is delivery truth; neither a local diagnostic receipt nor the existence of the capture proves delivery. The script checks a supplied key before another capture, records its diagnostic receipt, and reports capture/notice failures by name.

That receipt, under `~/.local/state/opencode-companion/runon-alerts/`, contains only the alert id, detection time, source, repair status, parent, anchor and message id. There is no host inventory scan or alternate Manager selector.

## Re-execution and honest limits

OpenCode owns reuse of a before-hook outcome on a suspended idempotent call. Other re-executions can run detection and repair again. This plugin neither reaches into the MCP transport's private invocation map nor keeps a second repair-decision cache.

NEXUS owns invocation receipts: a matching retained terminal receipt answers a repeated call without rewriting; different repaired bytes under the same key are refused as a conflict. A call without a retained receipt can execute. A new model tool call has a new id and is new work.

**Tolerated:** capture may repeat if it landed before the notice commit failed, and an HTTP capture already dispatched before interruption can still land. The notice is at most once per key; neither capture nor transport is promised exactly once.

The tap sees OpenCode tool arguments, not arbitrary shell/Python writes or native Claude writes. A repair affects Workflowy execution, not previously persisted raw OpenCode arguments. Detector silence is not proof that all prose is correctly spaced.

## Operating and checking

Commit and publish plugin/config changes before the Manager loads them through the existing controlled activation. Source constants alone do not prove a loaded hook. `oc.sh source status --json` identifies publication; a labelled TEST write and exact readback establish execution separately, when the release plan calls for that proof.

Targeted offline checks use the project runner, `bash scripts/run_tests.sh scripts/test_runon_detector.py scripts/test_oc_runon_alert_clean.py`; the plugin's own Node tests remain `node --test scripts/test_runon_safeguard.mjs`. Use isolated fixtures, not live records. The standalone detector CLI reads a supplied file and vocabulary and reports its findings without changing the file.
