# Delete guard

> Destination 2 guide reconciled against joined `O11` (`scripts/oc_delete_guard.py`), Unit 3, Unit 8 and F5/F8 at `d2/part2 @ c0d11e6e1` (active `H7` retained-seam line marked for the final changed-dependency check).

An agent shell delete is checked before execution. `scripts/claude_headless/delete_guard.py` and `delete_guard_shell.py` own the static shell/path policy; `scripts/oc_delete_guard.py` is the bridge; `scripts/backup/decisions.py` owns approved decisions. The guard stays fail-closed. Its review route is the Desk, not a separate reviewer process.

Architecture: [opc-delete-guard](architecture/opc-delete-guard.md). Related: [backup](backup.md), [tripwire](tripwire.md), Database Design [ap:CQBBJZ], Unit 3 [ap:FWA0FU] and Unit 8 [ap:22G3A3].

## What the check knows

The shell reader analyzes actual shell semantics: command-scoped prefix assignments, standalone assignments, cwd, expansion and recognized recursive-delete forms, including nested shell text and heredocs. `HOME=… command` does not change a later command's HOME. Unresolved targets or parser failure on delete-bearing text are not allowed as though they were safe.

The fixed policy in `config/delete-guard.json` retains its protected roots, History-managed `managed_home_rel` stores, scratch/cache/worktree allowances and default refusal. Protected roots (`code='danger'`) take precedence; any path overlapping `managed_home_rel` (exact root, descendant, non-protected ancestor, or matching glob) refuses unconditionally with `code='managed'` ahead of `allowed()` and approved decisions, directing operators to `oc.sh history purge --key K [--apply]` without `oc.sh backup decide` or waking `role:desk`. An approved decision can admit its exact verified target on `code='default'`; it does not override protected-root or managed-store rules.

The guard cannot inspect an arbitrary script's later implementation or every obfuscated command. The sentinel and backups cover different risks; the shell check does not promise to see product-code deletion.

## Identity and mode

OpenCode supplies the session's native `parentID` chain, nearest first. The bridge calls `Room.session_chain` once and passes the first rowed session's id, role, program, parent and socket with cwd. It does not infer that a non-relay role is unguarded. A session with no row still gets path checks, with no session-scoped admission. Unknown coverage denies in enforce mode.

The relay-leg check is separate: `oc.sh room relay roots --chain … --json` decides whether a call is inside a relay leg and supplies its recorded roots. An outside answer there removes no delete protection.

N-3, `operations.delete_guard_mode`, is the live mode fact in `engine.sqlite3`. Every hook reads it through Room at the check. An absent or unreadable mode enforces and explains why. The primary's explicit switch remains:

```text
oc.sh delete_guard mode
oc.sh delete_guard mode enforce|shadow|off [--expected-version N]
oc.sh delete_guard status
oc.sh delete_guard check --cwd DIR -- COMMAND
oc.sh delete_guard check --with-decisions -- COMMAND
```

Use the absolute repository launcher. `off`, `shadow` and `enforce` remain deliberate operator choices; a legitimate approved deletion needs no mode change.

Without `--with-decisions`, `check` uses the pure shell/path judge, ignoring live mode and the approval ledger.
With `--with-decisions`, it calls the shared check with live N-3 mode and the decision store, but does not supply a hook notice sender.
Successful decision admission in enforce mode may stamp `admitted_at` and write admission receipts even though the supplied command is never executed.
Non-execution is not a promise of read-only admission metadata.

## An approved delete

The shared backup ledger is `~/.local/state/opencode-companion/backup/decisions/`. `backup.decisions.load_active` reads it; a corrupt active record fails by name. `verify_and_admit_for_guard` verifies the recorded target and live-holder evidence before admitting a shell delete. Unknown evidence or a changed witness does not count as approval.

The product-code door is `oc.sh backup decide --action delete --by-role ROLE --by-ref REF --reason-file F --apply PATH`, or `oc.sh backup apply-decisions DECISION_ID` for a recorded decision. Supply the actual authority role, reference, reason file and canonical path. The Desk uses it under its own I-3 identity. The shell door uses that same approved target rather than a second approval file. Receipts, shrink credits and reconciliation remain with the backup owner.

## When the guard says no

For non-managed denials, the refusal names the reason and the Desk route, `oc.sh ask "role:desk"`, or `--manager primary` for a direct primary ask. Put the question in a file and give it a key. Routine review follows the next inbox and Desk windows, about ten minutes; a refusal is not a request for Dan to delete it manually.

History-managed refusals (`code='managed'`, `config/delete-guard.json::managed_home_rel`) cannot be approved via `oc.sh backup decide`: the refusal points directly to `oc.sh history purge --key K [--apply]` (or leaving session-local files for History lifecycle cleanup) and emits no `role:desk` notice.

For every other denial, the hook's own denial act sends one keyed notice to `role:desk` through `delete_guard.check()`'s single notice gate, using the engine's tool-call identity: `delete-guard:‹session›:‹call id›`. A retry of the same call is one notice; a later distinct call can request a new review. The command's text hash is not the operation id. Notices for protected-root (`code='danger'`) refusals state that `oc.sh backup decide` cannot approve them.

The Desk records approved non-managed decisions through `oc.sh backup decide` and answers asks through `oc.sh room answer M-‹n› --file F`. The asking session uses `oc.sh ring` for a later wake and Room for the answer. There is no approval-window poll or private review state to inspect.

## Hooks and failures

- Claude's PreToolUse path calls the shared evaluator with the hooked session's I-3 identity.
- OpenCode's Effect-native `execute.before` hook checks direct and nested calls on their own call ids, runs the bridge through `runScopedJSON`, and rejects that call directly with `Tool.Error`.
- Neon's pre-tool path uses the same policy and native tool-call identity.

The OpenCode child runner kills and reaps its process group on scope interruption; it has no local judge deadline. A failed bridge or crashed judge is a named denial in enforce mode. The notification actor uses the declared O21 route, never a job identity borrowed from an agent-hosting service's cgroup.

The mode, static path policy, session-chain facts and approval ledger each have one owner. Tests exercise them on isolated stores and fixture paths through `bash scripts/run_tests.sh`; a live destructive probe is not a prerequisite for an ordinary delete.
