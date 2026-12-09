# The delete guard: 6-step precedence, approved-decision admission, and reviewer seam

**Beacon tag:** `opc-delete-guard` (the rule library, its shell reader, the reviewer, the
CLI, the OpenCode plugin, and the shared decision seam in `scripts/backup/decisions.py`).
The hooks that call it sit in the host's files and keep their own tags (`opc-claude-seats`,
`opc-manager`).

**Scope:** the guard as shipped on v2 (MasterSpec `[ap:K22O85]` §5.9, program `[ap:64F35O]`):
the three agent hooks (Claude Code, OpenCode, Neon), the one entry point `delete_guard.check`,
the pure 6-step `evaluate()` policy (adding step 4 `approved_decision` strictly after
`allowed()` while reserving step 0 `MANAGED` for P4 rev 2.9 N1.5 `[ap:AK9X3T]`), lazy
decision-store verification and admission with zero Opus reviewer calls, the updated reviewer
`SYSTEM` prompt, `oc.sh delete_guard check --with-decisions` and `status`, and the product-code
delete door `oc.sh backup decide --action delete --apply`. Contract page:
[docs/delete-guard.md](../delete-guard.md).

## From a shell call to a verdict

```mermaid
flowchart TD
    Hooks["Three agent hooks, one entry point<br/>Claude PreToolUse · OpenCode delete-guard.ts bridge · Neon Runtime.pre_tool"]
    Check["delete_guard.check(command, cwd, session, backend)"]
    Pre{"PREFILTER:<br/>a delete token in the text?"}
    Mode{"mode.json (live switch)<br/>off / shadow / enforce"}
    subgraph PureJudge["Pure delete_guard.judge / evaluate(finding, env, *, approved=None) — ZERO disk I/O"]
        Judge["shell.analyze -> shell.detect<br/>(recursive everywhere; plain rm/unlink/agy clean inside MANAGED per P4 N1.5)"]
        Step0{"0 · MANAGED (P4 N1.5):<br/>~/.gemini/antigravity-cli · claude-headless?"}
        Step1{"1 · Unresolved:<br/>Unk target or relative w/ unknown cwd?"}
        Step2{"2 · danger_hit:<br/>/, ~, ~/.config, ~/.local, ~/.claude, /home, /mnt, drives?<br/>(specific children INSIDE ~/.config pass!)"}
        Step3{"3 · allowed():<br/>/tmp, oc-scratch, repo build, mktemp, worktrees, ~/.cache?"}
        Step4{"4 · approved_decision (pure membership):<br/>not is_glob(path) and path in approved?"}
        Step5["5 · default refuse (code='default')"]
    end
    RuleM["refused by rule, no review:<br/>prints oc.sh history prune --key K [--now]"]
    LazyLoad["check() lazy I/O ONLY on pass-1 code='default':<br/>backup.decisions.load_active() -> re-run pure evaluate pass 2 (approved=active_map)"]
    Verify["verify_and_admit_for_guard:<br/>OUTSIDE lock: realpath + lstat + -shm-immune file mtime + /proc/*/fd + SingletonLock<br/>INSIDE decisions.lock (<1ms): JSON CAS + O(1) lstat -> stamp admitted_at (stays active until gone)"]
    Reconcile["reconcile_admitted (next run_tier before shrink check, or on inode change):<br/>inode gone -> write shrink credit + mirrored receipt -> move active/ to consumed/"]
    Mismatch["Refused without reviewer (witness_changed or held_in_use):<br/>names live PID / changed file -> oc.sh backup unaccounted (0 Opus calls)"]
    Decide["_decide (exact-command review cache)<br/>-> spawn_review (Opus 5.5; updated SYSTEM has ZERO decision-store I/O,<br/>never bypasses step 4, never bounces to manual Dan delete, points to oc.sh backup decide --apply)"]
    Run["command runs (0 Opus calls on approved)"]
    Deny["denied with refusal message<br/>(shadow: logged, not stamped, not denied)"]
    ProdDoor["Product-code door: oc.sh backup decide --action delete --apply<br/>(zero PREFILTER tokens -> backup.vault.execute_approved_delete -> receipt LAST -> consumed/)"]

    Hooks --> Check --> Pre
    Pre -->|"no (~97% of calls, incl. oc.sh backup decide)"| Run
    Pre -->|"yes"| Mode
    Mode -->|"off"| Run
    Mode -->|"shadow or enforce (pass 1: approved=None)"| Judge --> Step0
    Step0 -->|"yes (code='managed')"| RuleM --> Deny
    Step0 -->|"no"| Step1
    Step1 -->|"yes (code='unresolved')"| Decide
    Step1 -->|"no"| Step2
    Step2 -->|"yes (code='danger')"| Decide
    Step2 -->|"no"| Step3
    Step3 -->|"yes (all targets allowed)"| Run
    Step3 -->|"no"| Step4
    Step4 -->|"yes (pass 2: all targets in approved)"| Verify
    Step4 -->|"no (pass 1: approved=None)"| Step5 --> LazyLoad
    Step4 -->|"no (pass 2: any target unapproved)"| Decide
    LazyLoad -->|"active_map empty"| Decide
    LazyLoad -->|"pass 2: approved=active_map"| Step0
    Verify -->|"pass (admitted_at stamped; retries cleanly if shell fails)"| Run
    Verify -->|"fail (in use / swapped / changed)"| Mismatch --> Deny
    Run -.->|"on completion / next run_tier"| Reconcile
    Decide -->|"unused ALLOW <=15m"| Run
    Decide -->|"DENY <=24h / pending / new"| Deny
    ProdDoor -.->|"shares same ext4 decisions ledger"| Verify
```

## The 6-step policy, exactly

Pure `evaluate(finding, env, *, approved=None)` performs zero disk I/O and tags every refusal
with a typed `Refusal.code` (`'managed' | 'unresolved' | 'danger' | 'default' | 'guard_error'`):

0. **`MANAGED` (`code='managed'`, owned by P4 rev 2.9 N1.5 `[ap:AK9X3T]`):** Reserved in
   `Refusal.code` and never lifted by `approved`. On the sequential host merge lane, `U5` landed
   step 4 first with `'managed'` reserved so `[ap:AK9X3T]` N1.5 inserts step 0 cleanly ahead of
   step 1 without conflict (refusing deletes inside `~/.gemini/antigravity-cli` or
   `~/.local/state/opencode-companion/claude-headless` with `oc.sh history prune --key K [--now]`).
1. **Unresolved (`code='unresolved'`):** `targets is None`, `Unk`, or a relative target with an
   unknown `cwd`: refused, fail-closed.
2. **Protected (`code='danger'`, `danger_hit`):** target is or contains `/`, `$HOME`,
   `~/.config`, `~/.local`, `~/.claude`, `/home`, `/mnt`, `/mnt/<a-z>`, `/mnt/wsl`, or
   `/mnt/wslg` (unless a same-command `mktemp`): refused even if listed in `approved`. Specific
   child folders strictly *inside* `~/.config`, `~/.local`, or `~/.claude` pass `danger_hit`.
3. **Allowed (`allowed`):** strictly under `/tmp`, `/mnt/c/tmp`, or `/var/tmp`; under
   `…/__repos/oc-scratch/‹project›/‹anything›`; a build folder inside a repository; a same-command
   `mktemp` folder; `git worktree remove`; inside `…/__repos/oc-worktrees/‹name›` or
   `.codenomad/worktrees/‹name›`; under `~/.cache/`.
4. **Approved decision (`approved_decision`):** literal non-glob canonical path present in the
   caller's pure `approved` set: allowed and recorded for witness/holder admission in `check()`.
5. **Default refuse (`code='default'`):** everything else is refused as "not provably inside a
   scratch, temp or worktree folder".

## Lazy decision admission vs. reviewer

- **Pass 1 (~99%+ of calls, zero decision-store I/O):** `check()` runs pure `judge(command, cwd, env)`.
- **Pass 2 (only on `refusal.code == 'default'`):** `check()` lazily imports `backup.decisions`,
  loads active `delete` targets from `~/.local/state/opencode-companion/backup/decisions/active/`,
  and re-runs `_judge_with_matches(..., approved=active.delete_paths)`. If *any* target in the
  command still refuses (mixed approved + unapproved or `danger_hit`), nothing is admitted and
  control falls through to `_decide`.
- **Admission (`verify_and_admit_for_guard`):** When every target is approved, `decisions.py`
  verifies outside `decisions.lock` (parent realpath, `lstat` inode/type, `-shm`-immune file
  `max_data_mtime_ns`, `SingletonLock` target, zero `/proc/*/fd` open fds, dead lock PID), then
  holds `decisions.lock` `<1 ms` strictly for JSON CAS + O(1) `lstat` re-check (refusing
  `state == "executing"` so vault and shell never race). In `enforce` mode it stamps `admitted_at`
  (keeping `state == "active"` so a failed or killed shell delete retries cleanly on the same
  inode), logs `allowed_by_decision`, and returns `Decision(False, None, ...)` with **0 Opus
  reviewer calls**. In `shadow` mode (`dry_run=True`), it logs `would_allow_by_decision` without
  stamping. A witness or live-holder failure refuses immediately (`refused_decision_mismatch`)
  naming the PID or changed field and pointing to `oc.sh backup unaccounted` (0 Opus calls).
- **Reconciliation (`reconcile_admitted`):** At the start of every `backup.engine.run_tier`
  (before shrink checks) or on guard re-entry when an admitted inode is absent or replaced,
  `reconcile_admitted` writes the witnessed `ShrinkCredit`, writes/mirrors the completion receipt
  (`post_state="deleted_by_shell"`), stamps `consumed_at`, and moves completed decisions
  `active/ → consumed/`.
- **Reviewer (`delete_guard_review.review`):** `prompt(record)` performs zero decision-store I/O
  so the reviewer never becomes a second `ALLOW` path bypassing witness/holder checks. `SYSTEM`
  distinguishes protected roots (`~/.config` itself) from specific child folders, explicitly
  forbids manual-delete bounces onto Dan, and directs unapproved or unresolved non-scratch paths
  to `oc.sh backup unaccounted` and `oc.sh backup decide --action delete --apply <canonical_path>`.

## What that means for common commands

| An agent's command | Verdict | Why |
|---|---|---|
| `oc.sh backup decide --action delete --apply <canonical_path>` | **runs immediately** | zero `PREFILTER` tokens; executes directly through `backup.vault.execute_approved_delete` with witness, live-holder check, and mirrored receipt |
| `rm -rf ~/.config/tool/stale-dir` *(with active delete decision)* | **runs (0 Opus calls)** | passes `danger_hit`, matches step 4 `approved_decision`, verified and stamped `admitted_at` in `enforce` mode without toggling `shadow` |
| `rm -rf ~/.config` *(even if somehow in `approved`)* | refused (`code='danger'`) | step 2 `danger_hit` runs strictly before step 4 `approved_decision` |
| `rm -rf ~/.config/tool/stale-dir` *(no decision)* | refused (`code='default'`), reviewed | default refusal names `oc.sh backup decide --action delete --apply`; reviewer never bounces manual delete to Dan |
| `rm -r ~/.gemini/antigravity-cli/brain/‹id›` | refused (`code='managed'` once N1.5 merges; `default` until then) | step 0 `MANAGED` owned by `[ap:AK9X3T]` N1.5 (`Refusal.code='managed'` reserved; never lifted by `approved`) |
| `rm -rf ~/oc-worktrees/‹name›` | refused (`code='default'`), reviewed | worktree allowance names the E: folder; `git worktree remove` is allowed for either |
| `python3 cleanup.py`, a delete written to a file and run later | **runs** | the guard reads command text, not scripts (sentinel tripwire + 15-minute backups are the backstop) |

## State, loading and cost

- **Guard state** in `~/.local/state/opencode-companion/delete-guard/`: `mode.json` (live switch,
  read on every delete-token call; stays in `enforce`), `events.jsonl` (rotated at 1 MB to
  `events.1.jsonl`, now recording `allowed_by_decision`, `would_allow_by_decision`, and
  `refused_decision_mismatch`), `reviews/RID.json`, `reviewer.log`.
- **Shared decision ledger** in `~/.local/state/opencode-companion/backup/decisions/` (owned by
  `scripts/backup/decisions.py`; zero second approval store under `delete-guard/`).
- **CLI inspection:** `oc.sh delete_guard status` reports `allowed by decision` counts and the
  live `active delete decisions` count; `oc.sh delete_guard check --with-decisions -- '<cmd>'`
  exercises the full `check()` admission path honoring `mode.json` without executing the shell
  command.
- **Loading:** Claude and Neon seats load `delete_guard.py` at host startup (updated at the next
  warm host restart); OpenCode's `plugins/delete-guard.ts` keeps `PREFILTER` byte-identical and
  spawns `scripts/oc_delete_guard.py bridge` from its published activation commit (updated at the
  next OpenCode activation). `mode.json` and active decision files take effect immediately with
  zero restart.
- **Fail-closed:** a parser failure (`guard_error`) is refused and reviewed; a broken or absent
  decision store never allows an unapproved command (`_admit_by_decision` fails closed back to
  the default refusal); a failed OpenCode bridge refuses in `enforce` and passes in `shadow`.
