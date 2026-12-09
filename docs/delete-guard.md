# Delete guard — recursive deletes outside scratch are refused, approved decisions admit cleanly, and a reviewer judges the rest

On 11-23 an agent ran `HOME="$(mktemp -d …)" python3 probe.py; rc=$?; rm -rf "$HOME"`. A prefix
assignment applies only to its own command, so `rm -rf "$HOME"` deleted the real home
(`[ap:RQIZKK]`). The delete guard refuses such a call before anything in it runs, on every shell
call of every agent across **three hooks**: Claude Code (all roles, Managers included), OpenCode,
and Neon. Explicitly recorded delete decisions in the shared backup decision ledger admit
verified paths deterministically in `enforce` mode with **zero reviewer calls** (never toggling
`shadow` or `off`), while a Claude reviewing agent judges remaining refusals.

This page is the contract. The rule library is `scripts/claude_headless/delete_guard.py` with its
shell reader `delete_guard_shell.py`, shared decision seam `scripts/backup/decisions.py`, and
reviewer `delete_guard_review.py`. Architecture: `docs/architecture/opc-delete-guard.md`. The
Claude hook is `NativeSession.hook_callback` (via `NativeSession.delete_guard`), the OpenCode
plugin is `plugins/delete-guard.ts`, and the Neon hook is `Runtime.pre_tool`. Python and Node
hooks pass the shared vectors `scripts/fixtures/delete_guard_vectors.json`.

## What it refuses & the 6-step precedence

A **recursive delete** (`rm -r`/`-R`/`--recursive`, `rmdir -p`, `find … -delete` / `-exec rm`,
`xargs rm -r`, `git clean -fd[x|X]`, `git worktree remove`, `rsync --delete`, `rimraf`, Node
`rmSync`/`fs.rm` with `recursive`, PowerShell `Remove-Item -Recurse`, `rd /s`, Python
`shutil.rmtree(…)` via tokenizer, and any of these inside `bash -c`, `sh -c`, `eval`, `trap`, or
shell heredocs) is judged by pure `delete_guard.evaluate(finding, env, *, approved=None)` (zero
disk I/O) in a fixed precedence whose typed `Refusal.code` names the step:

0. **`MANAGED` (`code='managed'`, reserved for P4 rev 2.9 N1.5 `[ap:AK9X3T]`):** Reserved in
   `REFUSAL_CODES` and never lifted by `approved`. Once N1.5 lands step 0 ahead of step 1 on the
   host merge lane, deletes inside managed conversation stores (`~/.gemini/antigravity-cli`,
   `~/.local/state/opencode-companion/claude-headless`) are refused by rule without review and
   print `oc.sh history prune --key K [--now]`.
1. **Unresolved (`code='unresolved'`):** fail-closed on `targets is None`, `Unk` (`$(…)` other
   than `mktemp`/`pwd`/`dirname`/`basename`/`realpath`, harness/input variables, unfollowable
   `cd`, Python expressions), or relative targets with unknown `cwd`. A parser failure on a
   command carrying a delete token is refused as `code='guard_error'`, never allowed.
2. **Protected roots (`code='danger'`, `danger_hit`):** anything that is or holds `/`, `$HOME`,
   `~/.config`, `~/.local`, `~/.claude`, `/home`, `/mnt`, `/mnt/<a-z>`, `/mnt/wsl`, or
   `/mnt/wslg` (unless a same-command `mktemp`) is refused whatever else allows it — even if
   listed in `approved`. **Specific child folders strictly inside `~/.config`, `~/.local`, or
   `~/.claude` pass `danger_hit`.**
3. **Allowed folders (`allowed`):** strictly under `/tmp`, `/mnt/c/tmp`, `/var/tmp`;
   `…/__repos/oc-scratch/‹project›/‹anything›` (never `oc-scratch` or a project folder itself);
   a same-command `mktemp` folder; `git worktree remove`; inside `…/__repos/oc-worktrees/‹name›`
   or `.codenomad/worktrees/‹name›`; `~/.cache/‹anything›`; and repository build output
   (`node_modules`, `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `build`, `dist`,
   `.tox`, `.nox`, `htmlcov`, `coverage`, `.next`, `.turbo`, `target`, `*.egg-info`, …).
4. **Approved decision (`approved_decision`):** a literal non-glob canonical path present in the
   caller's pure `approved` set.
5. **Default refuse (`code='default'`):** everything else (including sibling clones
   `__repos/‹repo›-‹suffix›`, primary checkouts, `/home/…/oc-worktrees/…`, and unapproved child
   paths under `~/.config`).

**Real shell semantics:** prefix assignments (`HOME=… python3 …`) apply only to that command;
bash expands a command's arguments before its prefix assignments apply; standalone assignments
and `export` update the shell; `cd` tracks cwd; `for x in …` binds literal lists; unset variables
expand empty; globs match as patterns (`~/*` hits `~/.config`).

**What no text guard sees:** a delete inside a script the command runs (`python3 x.py`,
`bash x.sh`), a delete written to a file and run later, deliberate obfuscation, or product code
(which never passes through agent shell hooks). The sentinel tripwire and 15-minute backups
(`docs/backup.md`) are the backstop.

**Cost on ordinary calls:** ~97% of shell calls carry no `PREFILTER` delete token and return
immediately after one regex check (zero parse, zero file I/O). Commands with a delete token parse
in ~0.2 ms; pure `judge()` reads zero decision files on ~99%+ of calls.

## Step-4 approved-decision admission (zero Opus calls, `enforce` stays on)

When Dan, the Manager, or the Desk approves removing a non-scratch path (such as a leftover dir
surfaced by `oc.sh backup unaccounted`), **never toggle the guard to `shadow` or `off`**. Record
and execute the decision through the shared ledger at
`~/.local/state/opencode-companion/backup/decisions/` (`scripts/backup/decisions.py`,
`docs/backup.md` § *Unrecognized-path surfacing & approved-delete loop*):

- **Preferred product-code door:** `oc.sh backup decide --action delete --by-role ‹role› --by-ref ‹ref› --reason-file - --apply <canonical_path>`
  carries zero `PREFILTER` tokens and executes deletion directly through
  `backup.vault.execute_approved_delete` (witness + live-holder check + inode-pinned bottom-up
  unlink + mirrored receipt in `E:\WSL-Backup\receipts\deletes\`).
- **Guard-side shell door (step 4 in `delete_guard.check`):** Only when pass-1 `judge()` returns
  `code == 'default'`, `check()` lazily loads active `delete` targets from
  `backup.decisions.load_active()` and re-runs `_judge_with_matches(..., approved=active.delete_paths)`.
  If *any* target in the command still refuses (e.g. mixed approved + unapproved, or `danger_hit`),
  nothing is admitted and the command falls through to the reviewer. If every target matches:
  1. `backup.decisions.verify_and_admit_for_guard` verifies outside `decisions.lock`: parent
     realpath, `lstat` `(st_dev, st_ino, entry_type)`, `-shm`-immune file `max_data_mtime_ns`,
     `SingletonLock` target, zero `/proc/*/fd` open fds, and dead lock PID.
  2. Inside `<1 ms` `decisions.lock`, it performs JSON CAS + O(1) `lstat` re-check (refusing
     `state == "executing"` so vault and shell never execute the same target concurrently).
  3. In **`enforce`** mode it stamps `admitted_at` (leaving `state == "active"` so a failed or
     killed shell command retries cleanly on the same inode), writes the admission receipt
     (`executor="delete_guard.shell"`, `post_state="admitted_to_shell"`), logs
     `allowed_by_decision` in `events.jsonl`, and allows the command with **zero Claude Opus
     reviewer calls**. In **`shadow`** mode (`dry_run=True`), it logs `would_allow_by_decision`
     without stamping `admitted_at`.
  4. On witness mismatch or live holder, `check()` refuses immediately without spawning a reviewer
     (`refused_decision_mismatch`), naming the live PID or changed field and pointing to
     `oc.sh backup unaccounted`.
  5. On the next `backup.engine.run_tier` (before shrink checks) or on guard re-entry after the
     inode disappears or is replaced, `backup.decisions.reconcile_admitted` records the witnessed
     shrink credit, writes/mirrors the completion receipt (`post_state="deleted_by_shell"`), stamps
     `consumed_at`, and moves completed decisions `active/ → consumed/`.
- **Failure mode:** a missing or unreadable decision directory never allows an unapproved command
  (`_admit_by_decision` fails closed back to the default refusal).

## The reviewer

Any refusal not admitted by step 4 starts a reviewer in the background
(`oc_delete_guard.py review RID`, its own process session so restarts never stop it). It asks a
deciding Claude model, **never GPT**: Opus 5.5 at `max` effort, then `xhigh` if unavailable
(`reviewer` in `config/delete-guard.json`). It runs as a one-shot tool-less `claude -p` on the
host's pinned binary and selected Max login. `prompt(record)` reads **zero** files from the
decision store — the reviewer never bypasses step 4's witness/holder checks.

`SYSTEM` distinguishes protected roots (`~/.config` itself, `$HOME`, `/`) from specific child
folders inside them, explicitly **forbids** bouncing work onto Dan (*"Never instruct the agent to
ask Dan to delete files manually"*), and directs unapproved or unresolved non-scratch paths to
`oc.sh backup unaccounted` and `oc.sh backup decide --action delete --apply <canonical_path>`.

- **ALLOW** lets that exact command (same text, same folder, same session) through **once** within
  `allow_window_minutes` (15).
- **DENY** answers the same command immediately for `deny_hold_hours` (24); for `code == 'default'`
  refusals, both `held_message` and `refused_after_deny` also point to `oc.sh backup decide --action delete --apply`.
- **No answer, unclear answer, failure, or timeout** (`review_timeout_seconds`, 300) records
  `failed` (stays refused); re-running after `review_stale_minutes` (10) starts a fresh review.
- At most `max_reviews_per_hour` (20) reviews start per hour.

`oc.sh delete_guard wait RID` polls up to 110 s (exits 0 on ALLOW, 1 on DENY/failed, 2 pending).

## The switch and CLI

```bash
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh delete_guard mode            # show
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh delete_guard mode enforce    # set
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh delete_guard status          # mode, counts, active decisions, events
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh delete_guard check --cwd DIR -- 'rm -rf …'              # pure judge (no mode, no writes)
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh delete_guard check --with-decisions -- 'rm -rf …'       # full check() admission path (honors mode.json; never runs command)
```

- **`off`:** nothing is parsed, logged, or refused.
- **`shadow`:** refusals are logged and reviewed, nothing is refused, and step 4 dry-runs
  (`would_allow_by_decision`, zero `admitted_at` stamps).
- **`enforce`:** fresh install default (`config/delete-guard.json`) and live operational state;
  keep it in `enforce` (use `oc.sh backup decide` for legitimate non-scratch deletes).

The live switch `~/.local/state/opencode-companion/delete-guard/mode.json` is read on every
delete-token call by all three hooks with no restart. `status` reports the mode, the last 24
hours' refusals (enforced and shadow), `allowed after review`, `refused after a DENY`,
`allowed by decision` (plus `would allow by decision (shadow)` and `refused decision mismatch`
when non-zero), verdicts, pending reviews, the live `active delete decisions` count read lazily
from the shared backup store, and recent events with masked commands.

## The three hooks

These are agent tool hooks, not checks on commands typed in an interactive terminal.

- **Claude Code:** the host's PreToolUse hook (`INITIALIZE_HOOKS`, registered at launch for
  `Bash|Grep|Glob`) calls `NativeSession.delete_guard` → `delete_guard.check` on every Bash call
  not refused by the root-search guard. Policy changes take effect at the next warm host restart;
  `mode.json` and active decision files apply immediately.
- **OpenCode:** `plugins/delete-guard.ts` (`execute.before` and the permission hook) checks the
  identical `PREFILTER` and reads `mode.json`; for any delete token while not `off`, it calls
  `python3 scripts/oc_delete_guard.py bridge` from OpenCode's activated commit (updated at the
  next OpenCode activation). A failed bridge refuses in `enforce` and passes in `shadow`.
- **Neon:** `Runtime.pre_tool` runs `delete_guard.check` on `run_command` after the root-search
  guard and logs outcomes as `agy_events` rows of kind `native shell guard`. Policy changes take
  effect at the next warm host restart.

## How often it fires & verification probes

Replayed over 319,940 corpus shell calls (102 long programs, 1,630.8 active program-hours), the
guard refused 195 calls (1 per 8.4 active hours) and caught the 11-23 command plus all 13
deliberate out-of-scratch deletes.

**Live probe (enforce mode, harmless nonexistent path):** run `rm -rf /mnt/e/__delete_guard_probe_zz`
once in a fresh seat — in `enforce` it must be refused before running.

**Approved-decision CLI probe (`enforce` mode, never runs the command):** create an inert dir and
active delete decision (without `--apply`), run
`oc.sh delete_guard check --with-decisions -- "rm -rf <path>"` (expecting `deny: false`,
`outcome: "allowed_by_decision"`, 0 Opus calls, `admitted_at` stamped), then remove it cleanly via
`oc.sh backup apply-decisions <decision_id> --takeover-shell`.

## Test vectors

`scripts/fixtures/delete_guard_vectors.json` holds shared `allow`/`refuse` vectors (including
step-4 `approved` precedence cases). `scripts/test_delete_guard.py` exercises Python `evaluate`,
`judge`, `check`, step-4 admission/retry/mismatch, reviewer `SYSTEM` rules, CLI `status` and
`check --with-decisions`, and the Claude hook. `node --test scripts/test_delete_guard.mjs` checks
byte-identical `PREFILTER` parity in `plugins/delete-guard.ts` and runs the shared vectors
through `cmd_bridge` (including `approved` forwarding in `judge_only`).
