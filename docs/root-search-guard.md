# Root-search guard — the Claude host refuses whole-tree searches from a root

A recursive search started at a repository root or above walks everything under it: on `/mnt/e`
(DrvFs), the companion repo's gitignored `tmp/` alone holds ~3,000 entries, and such a search hangs
for 1–6 minutes. The Claude host refuses these calls at the moment they are made, for every role
it runs (Manager, Conductors, lead seats, quick workers, helpers). This page is the contract: the
host check (`scripts/claude_headless/root_search.py`), its tests and the agents' prompt wording say
exactly this, and the shared test vectors (`scripts/fixtures/root_search_vectors.json`) are what any
other implementation (an OpenCode plugin) must also pass.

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
| **Ignore-aware search** (honors `.gitignore`) | Claude Code's **Grep** tool; shell `rg`, `fd`, `ag` | a fixed root only: **one repository root is allowed** |

A shallow depth limit is not a whole-tree walk and is allowed anywhere: `find -maxdepth` 0–2,
`tree -L` 1–2, `rg`/`fd --max-depth` 0–2. `git grep` and `git ls-files` are not walks.

**Starting paths.** A tool's `path`; with none, the session's working directory (an absolute Glob
`pattern` starts at its literal prefix). A shell command's path operands; with none, the current
folder. An operand `*` or `dir/*` counts as `dir` itself: the shell expands it to every top-level
entry. Other globs (`scripts/*.py`) and files are not roots.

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

- **The folder at the start of a Bash command is unknown** (the shell keeps the previous command's
  folder), so relative operands before an absolute `cd` (or `cd ~`) are unknown: a bare
  `grep -r foo .` with no `cd` is allowed.
- `cd "$DIR"`, `cd $(…)`, `cd -`, a relative `cd` from an unknown folder, `popd` past the stack:
  the folder is unknown from there on.
- Operands holding `$VAR`, `$(…)` or backticks; scripts (`bash x.sh`, `python …`).
- Any doubt in the lexer (an unterminated quote, an unbalanced `$(`) or an error in the check: the
  call is allowed. A parser error never refuses a call.

## The refusal

The host answers the `can_use_tool` request with
`{"behavior":"deny","message":"…"}`; the model sees the message as the tool's error. The message
names the refused piece, says why in one clause (a whole-tree walk at the root of X, which ignores
`.gitignore`), and what to do instead: the root's top-level folders (excluding `tmp`,
`node_modules`, `.git` and hidden folders) to name instead, or the Grep tool. The decision is
recorded where every permission is: the `permissions` row has `"behavior": "deny"` and a
`root_search` record (tool, piece, root, root kind, walk kind), and the `permission_decision` event
carries the same record.

**What the host sees.** The host answers only the calls Claude Code asks about. Claude Code allows
some calls itself without asking: read-only commands and Grep/Glob calls that stay inside the
session's own working directory (the Manager: `manager-sessions`; quick workers: `quick-worker`;
Conductors and lead seats: `$HOME`). Those never reach the host and are not refused. Every recorded
incident touched another folder (a `cd` elsewhere, or a path elsewhere), and those always ask.

## Test vectors

`scripts/fixtures/root_search_vectors.json` lists commands and tool calls with the expected
`refuse`/`allow`, the root a refusal names, and why, including the real incidents of the
investigation [ap:11HR3P] and Manager-Session-220's command. The environment they assume (the home
folder and which folders are repositories) is part of the file, so the vectors run anywhere:
`scripts/test_root_search_guard.py` runs them against the Python check.
