# The sentinel tripwire

> Destination 2 guide reconciled against joined `O9`/`O10` (`scripts/oc_tripwire.py`, `scripts/oc_tripwire_drill.py`), F5/F8, chrsw-b, `[ap:95BZJ7]`, and Dan's `[ap:CDRNX9]` Cut 6 at `d2/part2 @ c0d11e6e1`.

The tripwire complements [backups](backup.md) and the [delete guard](delete-guard.md). A sentinel's deletion or move trips the watcher. Existing command scopes are frozen and running turns interrupted; recovery can still use the ordinary memory-capped shell before the halt is lifted. This is Route (a), not a command whitelist or a second recovery tool.

Architecture: [opc-tripwire](architecture/opc-tripwire.md). Database Design [ap:CQBBJZ], Unit 8 [ap:22G3A3] and chrsw-b [ap:G9N051] own the rules.

## What runs where

| Component | Home and role |
|---|---|
| WSL watcher | Root `oc-tripwire.service`, installed at a commit-addressed path under `/usr/local/lib/oc-tripwire/commits/`. |
| Configuration | `/etc/oc-tripwire/sentinels.toml`: mode, ext4 and Windows sentinel lists, and the pinned script. |
| Halt | `/var/lib/oc-tripwire/halt.lock`: the live incident's halt fact; an unreadable halt fact is not treated as clear. |
| Incident and requests | `/var/lib/oc-tripwire/incidents/`, `trips/` and `resume/`: the watcher's own facts and operator requests. |
| Windows watcher | Task `oc-tripwire-e`, with files in `C:\ProgramData\oc-tripwire\`; watches E: and forwards trips into WSL. |

WSL uses inotify for ext4; Windows uses FileSystemWatcher for E:. A parent sentinel does not cover every child folder's deletion. The configured lists are the authority. `status` asks the Windows watcher's pipe whether it is armed; a fresh-looking state file is not that proof.

## Commands

Use `bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh`.

```text
oc.sh tripwire status
oc.sh tripwire mode off|observe|halt
oc.sh tripwire place
oc.sh tripwire trip --reason-file F
oc.sh tripwire resume [--kill-pid P …] [--force]
oc.sh tripwire drill [--popup]
oc.sh tripwire install [--mode M]
```

`off` is the deliberate switch before moving a watched folder or retiring a sentinel. `observe` records and alerts without freezing. `halt` performs the full halt. `place` restores missing sentinels in existing configured folders. Installation is an explicit Manager operation; this draft is not an instruction to activate it.

## The halt path

1. Write the incident WAL before halt.lock, then freeze each existing leaf `oc-mem-*.scope`. Keep the parent tools slice unfrozen so later recovery commands can run in new scopes.
2. Stop the witnessed outside processes working in the tripped zone, sparing the agents and every declared Engine Room service. Unverifiable identity is reported as `not known`, never signalled.
3. Pause the units declared `pause` in the one pinned registry: stop their active timers and freeze their active matching services under the recorded system or user manager. Freeze ordinary active user `oc-pass-[0-9]*` services, sparing `oc-pass-recovery-*` and `run`-class observers.
4. Interrupt through OpenCode's native interface (`GET /api/session/active` + `POST /interrupt`) and Claude's `Host.dispatch('interrupt_all')`. The host admits the latter only from `job:oc-tripwire` through I-3 peer attestation: kernel `SO_PEERPIDFD`, option 77, plus the declared system-unit and namespace checks. No agent-hosting unit gains job authority. **Neon (Antigravity) honestly records `not_available`** (session-level `engine-room.slice` scope stays; per-command Neon tool wrapping and fabricated Neon interrupts were cut by Dan under `[ap:CDRNX9]` Cut 6).
5. Freeze existing leaf scopes a second time after the interrupts, before sending the trip notice. Record the exact outcomes.
6. The watcher runs its notice act as `job:oc-tripwire`: direct keyed `Mail.send` to `role:primary`, with the incident, recovery commands and Dan's standing word [ap:9P73OJ]. The popup and recorded errors do not replace the message row.

The one timer registry is `config/field_ownership.toml`, including each unit's manager and `halt_class` (`pause` or `run`; the six `run` services are `usage-db-sample`, `oc-upgrade-watch`, `oc-infra-watch`, `oc-access-heal`, `oc-windows-watch`, and `oc-workflowy-tab`). Every timer installer enforces the registry at enable/update time through `oc_tripwire.check_timer_registry_for_enable` (no separate `check-unit` verb and no `ExecStartPre=` wrapper on any service).

## What can work while halted

The Manager and its recovery worker retain full capped shell access: investigate, use the whole of `oc.sh backup restore`, stop/start the relevant owner, explicitly close a session with `oc.sh seat close ‹S›`, and request `oc.sh tripwire resume`. No uncapped escape or special MCP adapter is needed.

Dan's standing recovery instruction [ap:9P73OJ] calls for an Opus max recovery fork, or a recovery quick program launched by a fork when the Manager's context is low. The current preferred Opus choice is 5.6; Dan's original quoted words remain unchanged in the notice. The primary starts it through the joined `--halt-recovery` door (`oc.sh seat quick --fork-self --halt-recovery [--override-context] --model anthropic/claude-opus-5-6 --variant max`, `scripts/oc_tripwire.py` / `scripts/oc_seat.py`), with the appropriate row and ordinary start protections. The printed fork commands target a Claude `role:primary`; a non-Claude primary uses its own way of forking itself, with `--halt-recovery`.

The X-13 registration is `operations.halt_recovery_sessions`: the primary's halt-recovery start records the incident/session pair at X1, and its child starts inherit registration there. It is not inferred from a title, a parent walk or a message key.

**X21 admits delivery while halted in exactly two cases:** the resolved recipient currently holds `role:primary`, or Room confirms that recipient's registration for this incident. The ordinary loop picks the message and a recovery pass rechecks the same gate in its claim transaction. Other mail waits for the halt to lift; there is no second deliverer. Ordinary messages to the current primary also pass under the first case.

## Resume is the watcher's act

`resume` is one request front end. It checks that the watcher runs, registers its incident watch, and sends the typed arguments to the root-only request inbox. An ordinary terminal with no session identity can still request recovery; its absent identity is a display fact, not an invented actor.

The watcher processes that request under its incident lock:

- It verifies the recorded process witnesses. Without `--force` or an explicit `--kill-pid` disposition, a positively alive outside witness prevents starting the resume; the refusal changes no resume arguments.
- `--kill-pid` names exact recorded witnesses, signalled through their verified pidfds. `--force` is the operator's explicit choice to continue without killing them; it never authorizes signalling an unverified process.
- It records the request, kills the named witnesses, and places the sentinels.
- It sends the keyed **resume-intent** notice before any release.
- It records each process continuation, command-scope thaw, pass/resume-unit thaw, frozen-service thaw and stopped-timer restart, under the recorded system or user manager.
- It sends the keyed **resume-outcome** notice, including every release outcome and interrupted session, before removing `halt.lock`. Unknown release outcomes remain visible and do not masquerade as completion.

Re-running the request resumes the watcher's recorded phases. After the outcome, send an explicit steer to interrupted work that should continue; thawing cannot revive an interrupted command.

## Reading and recovery

Read `tripwire status` and `incidents/‹iid›.json` with its Markdown account first. Use Room for message and session state, backup status for the vault's receipts, and the OS for unit/process facts. A suspected command or a displayed label is not authority to kill it.

The drill (`oc.sh tripwire drill [--popup]`, `scripts/oc_tripwire_drill.py`) exercises the real watcher on isolated scratch (`FakeHost` framed `!Q` `interrupt_all`, fake OpenCode server, and real Windows `oc_tripwire_watch.ps1 -Run` over its user-ACL named pipe) with dummy sentinels; it authorizes no live recovery. Tests use isolated paths, never Dan's stores. A Windows-side deletion is detected by the Windows task; WSL inotify alone cannot provide E: coverage.

**Tolerated under [ap:HAOAN5] and Desk D-676 point 3:** ordinary mail to the current primary is delivered during halt; an OpenCode recovery claim dying after its mark and a rare uncertain-delivery notice can wait for the halt to lift or explicit Mail resolution. If the primary dies while automatic recovery is paused, an operator starts or re-seats it directly. No special halted-mode settler is added.
