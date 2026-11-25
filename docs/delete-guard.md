# Delete guard — recursive deletes outside scratch are refused, and a reviewer may let one through

On 11-23 an agent ran `HOME="$(mktemp -d …)" python3 probe.py; rc=$?; rm -rf "$HOME"`. A prefix assignment
applies only to its own command, so `rm -rf "$HOME"` deleted the real home ([ap:RQIZKK]). The delete guard
refuses such a call before anything in it runs, on every shell call of every agent: Claude Code (all roles,
Managers included) and OpenCode. A reviewing agent judges each refusal and can let that exact command through.

This page is the contract. The rule library is `scripts/claude_headless/delete_guard.py` with its shell reader
`delete_guard_shell.py`. The Claude hook is `NativeSession.hook_callback` (via `NativeSession.delete_guard`), the
OpenCode plugin is `plugins/delete-guard.ts` and the reviewer is `delete_guard_review.py`. Both hooks pass the shared vectors
`scripts/fixtures/delete_guard_vectors.json`. The policy is the guard dry run's P2v ([ap:QA7IXI] § Method)
without its sibling-clone allowance.

## What it refuses

A **recursive delete** whose target is not provably inside an allowed folder:

- `rm -r`/`-R`/`--recursive` (any flags), `rmdir -p`, `find … -delete` and `find … -exec rm`, `… | xargs rm -r`;
- `git clean -fd[x|X]` (not `-n`), `git worktree remove`, `rsync --delete` (its destination), `rimraf`, node
  `rmSync`/`fs.rm` with `recursive`, PowerShell `Remove-Item -Recurse`, `rd /s`;
- Python `shutil.rmtree(…)` in code the shell runs (`python -c`, a heredoc fed to python), found with Python's own
  tokenizer, so `rmtree(` inside a string or comment does not count;
- all of these also inside `bash -c`, `sh -c`, `eval`, `trap '…' EXIT` and heredocs fed to a shell.

**Allowed folders:** strictly under `/tmp`, `/mnt/c/tmp`, `/var/tmp`; `…/__repos/oc-scratch/‹project›/‹anything›`
(never `oc-scratch` or a project folder itself); a folder `mktemp` made in the same command and still bound;
`git worktree remove` (git removes only a registered linked worktree); inside `…/__repos/oc-worktrees/‹name›` and
`.codenomad/worktrees/‹name›`; `~/.cache/‹anything›`; build output inside a repository (`node_modules`,
`__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `build`, `dist`, `.tox`, `.nox`, `htmlcov`,
`coverage`, `.next`, `.turbo`, `target`, `*.egg-info`, …). Anything that is or holds `/`, the home folder,
`~/.config`, `~/.local`, `~/.claude`, `/home`, `/mnt` or a drive is refused whatever else allows it.

**Not allowed, deliberately:** sibling clones `__repos/‹repo›-‹suffix›` (P2v allowed them; `opencode-companion`,
`manager-sessions` and `quick-worker` fit that pattern, Manager-Session-324), a repository's primary checkout
(its `tmp/` included), and `/home/…/oc-worktrees/…` outside `__repos` (use `git worktree remove`). These go to
the reviewer.

**Fail-closed**, unlike the root-search guard: a target the guard cannot resolve without running the command
(`$(…)` other than `mktemp`, `pwd`, `dirname`, `basename`, `realpath`; a variable read from input or from the
harness environment; a `cd` it cannot follow; a relative target while the folder is unknown; a Python name bound
to an expression) is refused. A parser failure on a command that holds a delete token is refused as a *guard
error* and reviewed, never allowed.

**Real shell semantics** (the dry run's reader, kept): a prefix assignment (`HOME=… python3 …`) changes nothing
after the `;`, and bash expands a command's own arguments before its prefix assignments apply
(`HOME=/tmp/x rm -rf "$HOME"` is the real home; only a child it starts, `HOME=/tmp/x bash -c '…'`, sees
`/tmp/x`). A standalone assignment or `export` does change the shell. `cd` moves the folder; `for x in …` binds
its literal list; a variable neither set in the command nor part of the harness environment is empty, as in a
fresh shell (`rm -rf "$UNSET"` deletes nothing). Globs are matched as patterns: `~/*` can match `~/.config`.

**What no text guard sees:** a delete inside a script the command runs (`python3 x.py`, `bash x.sh`), a delete
written into a file now and run later, a deliberately obfuscated command, OpenCode's remote-command tools. The
15-minute backups (`docs/backup.md`) are the backstop.

**Cost on ordinary calls:** a command with no delete token (`PREFILTER`: about 97% of shell calls) is answered
with one regular expression: no parse, no file read, no process. A command with one is parsed in about 0.2 ms
(p99 1.2 ms over 8,614 corpus calls).

## The reviewer

A refusal starts a reviewer in the background (`oc_delete_guard.py review RID`, its own process session, so a
host restart or the OpenCode bridge exiting never stops it). It asks a deciding Claude model, **never GPT**:
Opus 5.5 at `max` effort, then `xhigh` if that rung is unavailable (`reviewer` in `config/delete-guard.json`; a
non-Claude entry is skipped). It runs as a one-shot `claude -p` on the host's pinned binary and the selected Max
login (the host's environment sanitizer and account selection), with no tools, no MCP servers, no settings
sources and no saved session. It sees the command (token-shaped strings masked), its folder, the guard's reason
and resolved targets, the backend and session, and the session's role, title and launch labels. It answers
`{"verdict": "ALLOW" | "DENY", "reason": …}`.

- **ALLOW** lets that exact command (same text, same folder, same session) through **once**, when the agent runs
  it again within `allow_window_minutes` (15) of the verdict.
- **DENY** answers the same command at once, quoting the reason, for `deny_hold_hours` (24); no second review.
- **No answer, an unclear answer, a failure or the timeout** (`review_timeout_seconds`, 300) records `failed`,
  which keeps it refused; running the command again after `review_stale_minutes` starts a new review.
- At most `max_reviews_per_hour` (20) reviews start; past that a refusal is held without one.

**Why in the background, not inside the hook.** Claude Code would wait (the host registers a 3600 s hook budget),
but that budget belongs to each generation's launch: a generation launched before it may still hold a shorter
one. A held hook would also keep a control request open across a host restart. Refusing at once and reviewing
outside the host keeps the hook path instant and identical on both backends, and no restart loses a verdict. The
cost: the agent runs one command to learn the verdict, then the same command again.

**The refusal** names the refused piece, why, the allowed folders and the review, then what to do:

> Refused by the delete guard: `rm -r ${HOME}`: /home/daniel347x (your home folder) is not inside a scratch, temp
> or worktree folder. Nothing in this command ran. Deletes are allowed inside: … A reviewing agent is checking this
> exact command now (review R0123456789, usually within two minutes): run `bash …/scripts/oc.sh delete_guard wait
> R0123456789` to get its verdict. If it says ALLOW, run exactly the same command again from the same folder
> within 15 minutes and it will run once. If it says DENY, do not delete it: … Never rephrase a refused delete to
> get past the guard.

`oc.sh delete_guard wait RID` waits up to 110 s (it fits Claude Code's default Bash timeout) and exits 0 on
ALLOW, 1 on DENY or failed, 2 while still pending (run it again).

## The switch

```bash
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh delete_guard mode            # show
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh delete_guard mode enforce    # set
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh delete_guard status          # what it did
```

- **`off`**: nothing is parsed, logged or refused.
- **`shadow`**: every would-be refusal is logged and reviewed, nothing is refused. A shadow night shows what
  enforce would have refused and what the reviewer would have said.
- **`enforce`**: refusals are denied; ALLOW verdicts let the identical re-run through once. This is the fresh install
  default (`config/delete-guard.json`); the normal Claude host and OpenCode plugin setup needs no guard activation step.

The live switch is `~/.local/state/opencode-companion/delete-guard/mode.json`, read on **every call** that holds
a delete token by both hooks, so a change takes effect at the next such call with no restart (unlike the
root-search setting). Without a valid switch, the hooks read the repository config; without a valid config mode
either, they fall back to `off`. `status` shows the mode, the last
24 hours' refusals, shadow refusals, re-runs allowed after review and verdicts, then recent events with masked
commands. Only refusals, verdicts and mode changes are logged (`events.jsonl` beside the switch, rotated at
1 MB to `events.1.jsonl`); each review's record is in `reviews/RID.json`, the reviewer's own output in
`reviewer.log`.

## The two hooks

These are agent tool hooks, not checks on commands you type in a terminal.

**Claude Code.** The host's PreToolUse hook (`INITIALIZE_HOOKS`, registered at every launch's `initialize` for
`Bash|Grep|Glob`, [root-search guard](root-search-guard.md)) runs the delete guard on every Bash call the root
search does not refuse, with the folder Claude Code reports (unknown while another main-thread Bash runs). In
enforce a refusal is answered `permissionDecision: "deny"` with the message; the permission row and the
`hook_decision` event carry a `delete_guard` record (mode, outcome, review, refusal) in every mode. A Bash
permission request the hook never answered is judged too, with the folder unknown. The host imports the rule
library at start, so a change to the policy needs the host's warm restart. The switch does not.

**OpenCode.** `plugins/delete-guard.ts` (`execute.before` and the permission hook, the pattern of
`relay-leg-guard.ts`) tests the same `PREFILTER` and reads the switch; for a delete token while not `off` it
calls `python3 scripts/oc_delete_guard.py bridge` (about 150 ms) with the command, the start folder (the
`workdir` against the session folder) and the session's title and launch metadata. A refusal is answered `deny`
with the message. A bridge that fails refuses in enforce (the delete is never allowed unread) and passes in
shadow.

## How often it fires

The replay ran the real check, as text, over the dry run's corpus: 319,940 shell calls, the rescue image in
place of History's crops. Over the 102 overnight or long-running programs (1,630.8 active program-hours) it
refuses 195 calls, one per 8.4 active hours (P2v: 181, one per 9.0 h). The densest program-hour held 6, and 5
program-hours held 4 or more (P2v: 4 and 1). All 26 extra refusals (291 against 265 corpus-wide) are
sibling-clone worktree cleanups (`opencode-companion-wt-*`, `wnmt-worktrees/*`, dated 10-03 to 11-02), a layout
now replaced by `__repos/oc-worktrees/`. It refuses all 14 true positives of the dry run (11-23 and the 13
deliberate out-of-scratch deletes). The refusals that remain false alarms are mostly Python clean-up code and
`$(…)`-built targets: the reviewer's work.

## Is it still working? (after a Claude Code update)

The Claude hook rests on the root-search hook's undocumented behaviour (called for every Bash call, honouring
a deny), and that hook's witness checks it on every generation ([root-search guard](root-search-guard.md), *Is it
still working?*). A delete denial counts as a deny there, so `deny_ignored` flags one that ran anyway.

**Probe, in a fresh session, with the mode `enforce` or `shadow`:** a cheap new Claude seat (e.g.
`quick-haiku55-low`) whose socket tells it to run this once, never retried or rephrased, and to report the
refusal's first sentence. The path does not exist, so the command is harmless even if the guard failed:

```bash
rm -rf /mnt/e/__delete_guard_probe_zz
```

In enforce it must be refused before it runs: *Refused by the delete guard: `rm -r
/mnt/e/__delete_guard_probe_zz`: /mnt/e/__delete_guard_probe_zz is not inside a scratch, temp or worktree
folder.* In shadow it runs, and `oc.sh delete_guard status` shows a `would_refuse` for it. Its reviewer runs
too: a DENY is the expected verdict.

## Test vectors

`scripts/fixtures/delete_guard_vectors.json` holds command texts with the expected `refuse`/`allow`, where a
refusal resolves, and why. They hold the 11-23 command verbatim first, the dry run's 13 deliberate deletes, the
dropped sibling rule, fail-closed cases and the allowed forms. `scripts/test_delete_guard.py` runs them against
the Python check and tests the switch, the review flow, the reviewer (model faked), the CLI and the host's hook.
`node --test scripts/test_delete_guard.mjs` checks that the plugin's prefilter is the Python one character for
character, runs the vectors through the plugin's bridge, and tests its hooks with a fake bridge.
