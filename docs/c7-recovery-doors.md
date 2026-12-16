# C7 Recovery Doors (Claude Desktop / Plain WSL Terminal)

These are the two verbatim paste-in instruction blocks printed in C7 step 2 before step 3 (`[ap:ES80Z1]`, `[ap:NZNKJX]`, `§5.6`, `§10`, `§17`). Each block runs directly from a plain Claude Desktop chat or WSL terminal with zero Manager, Manager App, or engine running, and relies exclusively on first-class engine/OS readbacks (zero inferred state).

---

## Door 1 · Start a Manager

Use during the C7 interlude (or whenever no live Manager holds `role:primary`) to start the Claude host if needed, cold-bootstrap a fresh primary Manager on case 4, and read back host and session state directly.

Paste verbatim into Claude Desktop (replacing `<N>` with the next positive Manager session number, and `<EXEC_ID>` with the `session` / `record.execution_id` returned by `launch`):

```text
Start a fresh Engine Room Manager in WSL using these exact commands (no extra flags, no heuristics, no fallback):

1. Ensure the Claude host is running (idempotent if already up):
   bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_host.sh start

2. Cold-bootstrap role:primary via case 4 (replace <N> with the Manager session number; --first-input TEXT or --first-input-file PATH is optional; refuses loudly with primary_already_seated if a live Manager already holds role:primary):
   bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_manager_headless.sh launch --model anthropic/claude-opus-5-5 --effort high --number <N>

3. Read back the host health and the launched Manager's state directly (replace <EXEC_ID> with the returned execution_id):
   printf '{}' | bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_host.sh call health
   printf '{"execution_id":"<EXEC_ID>"}' | bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_host.sh call state

Report the exact execution_id, seat_number, host_pid, and state readback.
```

---

## Door 2 · Run the C7 Rollback

Use if C7 breaks the Manager or Manager App and you want to undo the cutover back to the pre-C7 system recorded in step 4's manifest. Runs standalone from persistent `E:\` with zero Manager, Manager App, engine, or Workflowy/NEXUS calls.

Paste verbatim into Claude Desktop (replacing `<activation_id>` with the C7 step-4 activation ID printed in step 2):

```text
What a rollback loses: whatever the new store has taken in since C7 step 6 (messages, decisions, rulings).

Run the staged C7 rollback script in WSL verbatim (no confirmation prompt, no Workflowy/NEXUS calls):

bash /mnt/e/__daniel347x/__Files/ManagerLibrary/backups/c7-rollback-<activation_id>/c7_rollback.sh --manifest /mnt/e/__daniel347x/__Files/ManagerLibrary/backups/c7-rollback-<activation_id>/manifest.json

Expected exit-0 readback line:
Rolled back to pre-C7 commit <pre-C7 SHA>; fresh pre-C7 Manager execution_id=<EXEC_ID>

If C7 step 9 (Unit 10 10c) had already run, c7_rollback.sh makes zero Workflowy/NEXUS calls and prints the on-disk path of 10c_manifest.json so any 10c-edited Workflowy pages can be restored from each saved pre_edit_note_path via the restored Manager.
```
