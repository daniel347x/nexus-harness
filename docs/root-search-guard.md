# Root-search guard — whole-tree searches from a root are refused

A recursive search started at a repository root or above walks everything under it: on `/mnt/e`
(DrvFs), the companion repo's gitignored `tmp/` alone holds ~3,000 entries, and such a search hangs
for 1–6 minutes. The Claude host refuses these calls at the moment they are made, for every role
it runs (Manager, Conductors, lead seats, quick workers, helpers). This page is the contract: the
host check (`scripts/claude_headless/root_search.py`), its tests and the agents' prompt wording say
exactly this, and the check passes the shared test vectors (`scripts/fixtures/root_search_vectors.json`).

**OpenCode sessions are not guarded.** The OpenCode side (a TypeScript port of the check in a
plugin, `plugins/root-search-guard.ts`) is held on branch `feat/root-search-guard-2`, not shipped
(to-do [ap:K9TT9Y]). When it ships, the port must pass these vectors as they stand here, including
every change made since that branch.

## Roots

- **Fixed roots:** `/mnt/e/__daniel347x/__Dan_Root/__repos` and every parent of it
  (`/mnt/e/__daniel347x/__Dan_Root`, `/mnt/e/__daniel347x`, `/mnt/e`, `/mnt`, `/`); every drive root
  `/mnt/‹letter›`; `$HOME` and its parent `/home`.
- **Repository roots:** every git top-level, i.e. a folder holding a `.git` entry (a directory, or a
  worktree's `.git` file): each repository and worktree under `__repos`, and the OpenCode source
  clone `~/diagnostics/opencode-src/opencode-v2.0.24`.

A subfolder of a repository is never a root, however large. Paths are compared after `~`
expansion, resolution against the tracked folder (below) and `.`/`..`/trailing-slash
normalization; symlinks are not resolved. `E:\…` and `E:/…` mean `/mnt/e/…`.

## What counts as a root search

| Kind | Commands and tools | Refused at |
|---|---|---|
| **Whole-tree walk** (ignores `.gitignore`) | shell `grep`/`egrep`/`fgrep` with `-r`, `-R`, `--recursive`, `--dereference-recursive` or `-d recurse`, and `rgrep`; `find`; `ls -R`; `tree`; `du`; `ack`; `rg`/`fd`/`ag` with ignore handling off (`rg -u`/`-uu`/`-uuu`, `--unrestricted`, `--no-ignore`, `--no-ignore-vcs`; `fd -I`/`-u`/`--no-ignore`/`--no-ignore-vcs`; `ag -u`/`-U`/`-a`); Claude Code's **Glob** tool, which walks everything under its `path` whatever the pattern | any root |
| **Ignore-aware search** (honors `.gitignore`) | Claude Code's **Grep** tool; OpenCode's `grep` and `glob` tools (ripgrep, 30 s timeout); shell `rg`, `fd`, `ag` | a fixed root only: **one repository root is allowed** |

A shallow depth limit is not a whole-tree walk and is allowed anywhere: `find -maxdepth` 0–2,
`tree -L` 1–2, `rg`/`fd --max-depth` 0–2. `git grep` and `git ls-files` are not walks.

**Starting paths.** A tool's `path`; with none, the folder the session stands in (an absolute Glob
`pattern` starts at its literal prefix). A shell command's path operands; with none, the current
folder. An operand `*` or `dir/*` counts as `dir` itself: the shell expands it to every top-level
entry. Other globs (`scripts/*.py`) and files are not roots.

**The folder a shell command starts in** (so `.` and other relative operands can be judged):

- **Claude Code** keeps one shell folder per session: it starts in the launch folder and a `cd`
  persists while it stays inside the session's working directories (Claude Code resets it to the
  launch folder otherwise). The host never models this. Its `PreToolUse` hook receives the folder
  from Claude Code itself (the hook input's `cwd`) before the call runs. That folder is **known**
  unless another main-thread Bash call of the session is still running, since that call may still
  move the shell before this one starts. In that case it is unknown. A session launched in a
  repository root therefore has `grep -rn foo .` refused, and the same command after `cd scripts`
  allowed.
- **OpenCode** (the vectors' OpenCode shapes, for the held port) starts every `shell` call as a
  fresh process in its `workdir` (relative to the session folder; `~` is the home folder), else in
  the session folder, so the folder is always known.

**Reading a pipe is not a search.** A `grep`, `rg`, `ag` or `ack` with no path operand after a `|`,
or under `xargs` (which supplies its operands), reads its input, not the tree.

## Chained commands: the whole command is judged before anything runs

1. A quote-aware lexer (not one regex) splits the command into pieces at `;`, `&&`, `||`, `|`, `|&`,
   `&` and newlines. Quoted text, comments and heredoc bodies are data.
2. The pieces are walked in order, tracking the folder: `cd`/`pushd`/`popd`, and `( … )` subshells
   restore it. Every `cd` is assumed to succeed.
3. Each piece is judged, and so is every command it contains: `bash -c '…'`/`sh -c '…'`/`eval`,
   `$(…)`, backticks and `<(…)`, behind wrappers (`timeout`, `env`, `nice`, `nohup`, `time`,
   `command`, `exec`, `sudo`, `stdbuf`, `xargs`).
4. **If any piece is a root search, the whole command is refused**, so nothing in it runs.

So `cd /mnt/e/…/opencode-companion && git status; grep -rn foo .` **is** a root search: the root
is never typed, but `.` is the repository root.

## Refuse only when certain

Whatever cannot be known without running the command is let through:

- **When the starting folder is unknown** (a Claude Code permission request, which carries no
  folder, or a hook call while another Bash runs), relative operands before an absolute `cd` (or
  `cd ~`) are unknown: a bare `grep -r foo .` is then allowed.
- `cd "$DIR"`, `cd $(…)`, `cd -`, a relative `cd` from an unknown folder, `popd` past the stack:
  the folder is unknown from there on.
- Operands holding `$VAR`, `$(…)` or backticks; scripts (`bash x.sh`, `python …`).
- Any doubt in the lexer (an unterminated quote, an unbalanced `$(`) or an error in the check: the
  call is allowed. A parser error never refuses a call.

## The refusal

The message names the refused piece, says why in one clause (a whole-tree walk at the root of X,
which ignores `.gitignore`), and what to do instead: the root's top-level folders (excluding `tmp`,
`node_modules`, `.git` and hidden folders) to name instead, or the Grep tool. The model sees it as
the tool's error, and nothing in the call runs.

**Claude Code: every call reaches the host.** Claude Code approves some calls itself without
asking (read-only commands and Grep/Glob calls inside the session's working directory), so the host
does not rely on permission requests. Every launch's `initialize` registers the host's own
`PreToolUse` hook for `Bash|Grep|Glob`. Claude Code sends every such call to it as a
`hook_callback` before any permission check, with the folder the shell stands in. A root search is
answered `permissionDecision: "deny"` with the message; any other call gets no opinion, and the
normal permission path follows without judging that call again. A permission request for a call
the hook did not see is still judged, with the starting folder unknown, and denied with
`{"behavior":"deny","message":"…"}`. Every decision is answered at once and recorded with the
permissions: the `permissions` row (`kind: "hook_callback"` for the hook) has `"behavior": "deny"`
and a `root_search` record (tool, piece, root, root kind, walk kind), and the `hook_decision` /
`permission_decision` event carries the same record ([host](claude-headless-host.md)).

## Test vectors

`scripts/fixtures/root_search_vectors.json` lists commands and tool calls with the expected
`refuse`/`allow`, the root a refusal names, and why. They include the real incidents of the
investigation [ap:11HR3P], Manager-Session-220's command, a session launched in a repository root,
OpenCode's tool shapes (for the held port), and a few exact messages. The environment they assume
(the home folder and which folders are repositories) is part of the file, so the vectors run
anywhere. `scripts/test_root_search_guard.py` runs them against the Python check; the held
TypeScript port must pass every one of them before it ships.
