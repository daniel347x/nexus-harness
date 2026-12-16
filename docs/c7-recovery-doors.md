# C7 Recovery Doors (Claude Desktop / Plain WSL Terminal)

These are the stage-specific verbatim paste-in recovery blocks printed in C7 step 2 before step 3 (`[ap:ES80Z1]`, `[ap:NZNKJX]`, LOCK amendment `packet-c7tail` `[ap:PGB6VJ]`, `§5.6`, `§10`, `§16`, `§17`). Each block runs directly from a plain Claude Desktop chat or WSL terminal with zero Manager, Manager App, or engine running, and relies strictly on first-class engine/OS readbacks (zero inferred state, zero process scans, zero heuristics).

## Activation intervals and explicit-abort rule (packet-c7tail G9)

While C7 proceeds between steps 3 and 8, the Claude host stays **stopped**. Never start a host while claiming that the same stopped-host cutover continues.

**Needing a new Manager during the stopped-host interlude (steps 3–8) explicitly ABORTS this C7 attempt.** Select the recovery block strictly from the operator's **recorded activation step** (never by scanning processes, checking timestamps, guessing whether a migration ran, or trying two launch paths until one works):

- **Before C7 step 3:** the ordinary pre-C7 Manager App New Manager press and pre-C7 Manager launch remain available as today.
- **Steps 3–5 (stopped-host interlude BEFORE step 6's publication, including before step 4 has finalized `manifest.json`):** use **Door 1A** below. No new build or schema has activated yet.
- **Steps 6–8 (from step 6's publication until step 8's new Manager door is usable) and any post-C7 rollback:** use **Door 1B / Door 2** below. Do not call the new build's launch against a half-cut-over store.
- **After step 8's new host answers `ready` and the new door is usable:** the post-C7 Manager App press and post-C7 case-4 cold bootstrap apply (listed at the end for reference only; never advertised as an interlude start during steps 3–8).

After either explicit abort branch (**Door 1A** or **Door 1B / Door 2**), the abandoned C7 attempt is over. Any later C7 attempt begins fresh at readiness (`§5.6` step 1) with a new announcement, stop sequence, and new `<activation_id>`.

---

## Door 1A · Abort C7 Before Step 6 and Start a Pre-C7 Manager (Steps 3–5)

Use when a new Manager is needed during the stopped-host interlude **before C7 step 6 has published** (`main` / `origin/main` and published snapshot are still pre-C7). Works even before step 4 has finalized `manifest.json`. Uses only the ordinary pre-C7 host and pre-C7 Manager launch — no post-C7 `--number`, case-4 seating, or `oc.sh room` commands.

Paste verbatim into Claude Desktop (replacing `<EXEC_ID>` with the `record.execution_id` returned by `launch`):

```text
Explicitly ABORT the current C7 attempt (recorded step is before step 6 publication; no new build or schema has activated) and start a fresh pre-C7 Engine Room Manager in WSL using these exact commands (no post-C7 flags, no heuristics, no fallback):

1. Restart the still-pre-C7 Claude host:
   bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_host.sh start

2. Launch a fresh Manager via the ordinary pre-C7 launcher (do NOT pass post-C7 --number or Room commands):
   bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_manager_headless.sh launch --model claude-opus-5-5 --effort high

3. Read back the pre-C7 host health and the launched Manager's state directly (replace <EXEC_ID> with the returned record.execution_id):
   printf '{}' | bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_host.sh call health
   printf '{"execution_id":"<EXEC_ID>"}' | bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_host.sh call state

Report the exact execution_id, host_pid, role, and live PID. The abandoned C7 attempt is now over; any later C7 attempt starts fresh with a new activation_id.
```

---

## Door 1B / Door 2 · Abort C7 From Step 6 Onward / Run the C7 Rollback

Use when a new Manager is needed **from step 6's publication until step 8's new door is usable**, or whenever you want to undo C7 back to the pre-C7 system recorded in `manifest.json`. Runs standalone from persistent `E:\` with zero Manager, Manager App, engine, or Workflowy/NEXUS calls; its existing final step launches and reads back a fresh pre-C7 Manager.

Paste verbatim into Claude Desktop (replacing `<activation_id>` with the C7 activation ID recorded in step 2):

```text
What a rollback loses: whatever the new store has taken in since C7 step 6 (messages, decisions, rulings).

Explicitly ABORT/undo this C7 attempt by running the staged standalone C7 rollback script in WSL verbatim (no confirmation prompt, no Workflowy/NEXUS calls; its final step launches and reads back a fresh pre-C7 Manager):

bash /mnt/e/__daniel347x/__Files/ManagerLibrary/backups/c7-rollback-<activation_id>/c7_rollback.sh --manifest /mnt/e/__daniel347x/__Files/ManagerLibrary/backups/c7-rollback-<activation_id>/manifest.json

Expected exit-0 readback line:
Rolled back to pre-C7 commit <pre-C7 SHA>; fresh pre-C7 Manager execution_id=<EXEC_ID>

If C7 step 9 (Unit 10 10c) had already run, c7_rollback.sh makes zero Workflowy/NEXUS calls and prints the on-disk path of 10c_manifest.json so any 10c-edited Workflowy pages can be restored from each saved pre_edit_note_path via the restored Manager. The abandoned C7 attempt is now over; any later C7 attempt starts fresh with a new activation_id.
```

---

## Post-Step-8 Reference · Post-C7 Cold Bootstrap (Only After Step 8's New Door Is Usable)

Do **not** use during steps 3–8. Once step 8's new host answers `ready` and the new Manager door is usable (or whenever no live Manager holds `role:primary` after C7), cold-bootstrap `role:primary` on case 4:

```text
1. bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_host.sh start
2. bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_manager_headless.sh launch --model anthropic/claude-opus-5-5 --effort high --number <N>
3. printf '{}' | bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_host.sh call health
4. bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh room session <EXEC_ID>
```

---

## Manifest Timing and Explicit Backup Inputs (packet-c7tail G3, G4, G5)

The ONE persistent `manifest.json` under `/mnt/e/__daniel347x/__Files/ManagerLibrary/backups/c7-rollback-<activation_id>/` is written in two explicit phases (zero sidecar files, zero journals, zero post-stop enablement synthesis):

1. **Start of C7 step 3 (before the first stop or disable):** capture each statically listed pre-C7 system and user unit's presence and native `systemctl is-enabled` value under `unit_enablement` and stage `c7_rollback.sh` (no SQLite backup arguments required; writes `manifest_complete: false`, which `c7_rollback.sh` refuses until finalized; an attended rerun with the same `<activation_id>` preserves these originals):
   ```bash
   bash scripts/c7_rollback_manifest.sh \
     --record-enablement \
     --activation-id <activation_id>
   ```

2. **After C7 step 4's stopped-writer backups (and before step 6's merge):** complete that SAME `manifest.json`, preserving step 3's `unit_enablement` verbatim and supplying every explicit backup/absence input:
   ```bash
   bash scripts/c7_rollback_manifest.sh \
     --activation-id <activation_id> \
     --engine-backup <step4_engine.sqlite3> \
     --host-backup <step4_host.sqlite3> \
     --v2-archive <step3_v2.sqlite3.gz> \
     --chatgpt-switch-archive <step3_chatgpt-switch.sqlite3.gz> \
     --usage-backup <step4_usage.sqlite> \
     --memory-index-backup <step4_memory_index.sqlite3> \
     --memory-claims-backup <step4_memory_claims.sqlite3> \
     --history-archive-backup <step4_history_archive.sqlite3> \
     --memory-vectors-target ~/.cache/opencode-companion/memory/vectors \
     --memory-vectors-tarball <step4_memory_vectors.tar.gz> \
     --sentinel-config /etc/oc-tripwire/sentinels.toml \
     --windows-backup-root 'E:\WSL-Backup' \
     --windows-distro Ubuntu
   ```
   - For any auxiliary store that did not exist before C7, pass its explicit absence flag (`--usage-absent`, `--memory-index-absent`, `--memory-claims-absent`, `--history-archive-absent`, or `--memory-vectors-absent`) rather than omitting the store; rollback removes any C7-created instance recorded absent.
   - Alternatively, pass `--memory-vectors-dir <stopped_writer_vectors_dir>` to have the manifest writer archive that directory atomically into the rollback folder.
   - Pass `--windows-wsl-user <user>` only where applicable to the restored `scripts/windows/wsl_backup_watchdog.ps1` parameter contract.
   - Target paths for memory index, memory claims, and History archive default from `config/memory.json` (`index_path`, `claims_db_path`) and `config/session-history.json` (`archive_path`), expanded explicitly against `--home-dir`.
