# The delete guard: what an agent's shell delete meets before it runs

**Beacon tag:** `opc-delete-guard` (the rule library, its shell reader, the reviewer, the
CLI and the OpenCode plugin). The hooks that call it sit in the host's files and keep their
own tags (`opc-claude-seats`, `opc-manager`).

**Scope:** the guard as it runs today: the three agent hooks, the one entry point, how a
command's text is judged, what the policy says, the reviewer and its record, and what the
guard never sees. Its contract page is [docs/delete-guard.md](../delete-guard.md), which
still describes two hooks; there are three. The guard judges the text of agents' shell
commands only. Product code that deletes (the host's forget, the backups' thinning, the
bookkeeping pack) never passes through it.

## From a shell call to a verdict

```mermaid
flowchart TD
    subgraph Hooks["Three agent hooks, one entry point"]
        CC["Claude Code: the host's PreToolUse hook<br/>NativeSession.hook_callback -> NativeSession.delete_guard<br/>every Bash call the root-search guard did not refuse"]
        OC["OpenCode: plugins/delete-guard.ts<br/>execute.before and the permission hook<br/>-> python3 scripts/oc_delete_guard.py bridge"]
        NE["Neon: Runtime.pre_tool on run_command<br/>after the root-search guard"]
    end
    Check["delete_guard.check(command, cwd, session, backend)"]
    Pre{"PREFILTER:<br/>a delete token in the text?"}
    Mode{"mode.json, read on this call<br/>off / shadow / enforce"}
    Judge["delete_guard.judge<br/>pure, never executes"]
    Shell["delete_guard_shell.analyze<br/>real shell semantics: prefix and standalone assignments,<br/>cd, mktemp, bash -c, eval, trap, heredocs, Python rmtree"]
    Detect["delete_guard_shell.detect<br/>records recursive delete forms only"]
    Eval{"delete_guard.evaluate, per target"}
    Decide["delete_guard._decide<br/>review record keyed by sha256(session, folder, command)"]
    Review["spawn_review: a detached oc_delete_guard.py review RID<br/>delete_guard_review.review: one claude -p, Opus at max,<br/>no tools; verdict ALLOW or DENY into reviews/RID.json"]
    Run["the command runs"]
    Deny["denied with the refusal message<br/>(shadow: logged, not denied)"]

    CC --> Check
    OC --> Check
    NE --> Check
    Check --> Pre
    Pre -->|"no: about 97% of calls"| Run
    Pre -->|"yes"| Mode
    Mode -->|"off"| Run
    Mode -->|"shadow or enforce"| Judge --> Shell --> Detect --> Eval
    Eval -->|"no finding, or every target allowed"| Run
    Eval -->|"a target is protected, outside the allowed folders,<br/>or cannot be resolved; a parser failure too"| Decide
    Decide -->|"an unused ALLOW for this exact command, under 15 minutes old"| Run
    Decide -->|"a DENY under 24 hours old, a review still pending,<br/>or a new refusal"| Deny
    Decide -->|"new refusal, under 20 reviews this hour"| Review
    Review -.->|"the agent reads it: oc.sh delete_guard wait RID,<br/>then runs the same command again"| Decide
```

## The policy, exactly

`evaluate` judges each target of each finding in this order:

1. **Unresolved** (a `$(…)` it cannot follow, a variable from the environment, a relative
   target with an unknown folder): refused.
2. **Protected** (`danger_hit`): the target is, or holds, `/`, the home folder, `~/.config`,
   `~/.local`, `~/.claude`, `/home`, `/mnt` or a drive: refused, whatever else would allow it.
3. **Allowed** (`allowed`): strictly under `/tmp`, `/mnt/c/tmp` or `/var/tmp`; under
   `…/__repos/oc-scratch/‹project›/‹anything›`; a build folder inside a repository; a
   `mktemp` folder made in the same command; `git worktree remove`; inside
   `…/__repos/oc-worktrees/‹name›` (the folder on E:) or `.codenomad/worktrees/‹name›`;
   under `~/.cache/`.
4. **Everything else:** refused as "not provably inside a scratch, temp or worktree folder".

The policy has no table of named stores and no per-path switch: a path is protected,
allowed, or refused by default.

## What that means for the stores History trims

| An agent's command | Verdict today | Why |
|---|---|---|
| `rm -r ~/.gemini/antigravity-cli/brain/‹id›` | refused, reviewed | not protected, not allowed: the default refusal |
| `rm -rf ~/.local/state/opencode-companion/claude-headless/antigravity/‹uuid›` | refused, reviewed | the same; `~/.local` being protected only forbids deleting `~/.local` itself or a folder that holds it |
| `rm -rf ~/oc-worktrees/‹name›` | refused, reviewed | the worktree allowance names the E: folder; `git worktree remove` is allowed for either |
| `rm ~/.gemini/antigravity-cli/conversations/‹id›.db` | **runs** | not a recursive form: `detect` records no finding |
| `agy conversations clean ‹id› --yes` | **runs** | `clean` passes the prefilter, and the shell reader knows no Antigravity form |
| `find ~/.gemini -name '*.db' -delete`, `python -c "shutil.rmtree(…)"` | refused, reviewed | recursive forms the reader finds |
| `rm -rf /var/lib/opencode-companion/runtime/opencode-companion/‹commit›` | refused, reviewed | the default refusal |
| `sqlite3 …/conversation_summaries.db 'delete from …'` | **runs** | no delete token |
| `python3 cleanup.py`, a delete written to a file and run later | **runs** | the guard reads command text, not scripts |
| `oc.sh history prune …` | runs | no delete token in its text |

The reviewer is the only admission for a refused path. It is told the command, the folder,
the guard's reason and the session's role; it knows nothing of History, of verified
originals or of recorded ids. On 2026-12-07 it twice denied a delete of one closed Neon
conversation's files by their recorded id, with "ask Dan to run or approve".

## State, loading and cost

- **State** in `~/.local/state/opencode-companion/delete-guard/`: `mode.json` (the live
  switch, read on every call that holds a delete token), `events.jsonl` (rotated at 1 MB to
  `events.1.jsonl`), `reviews/RID.json` (one record a refused command, never removed; the
  hourly cap reads the whole folder), `reviewer.log`. The Claude hook's decision is also on
  the permission row and a `hook_decision` event; Neon's is an `agy_events` row of kind
  `native shell guard`.
- **Loading:** the host imports the rule library at start, so a policy change reaches Claude
  and Neon seats at the host's next warm restart. OpenCode's plugin starts the bridge as a
  fresh process on each call that holds a delete token, from the plugin's own published tree
  (`sourceRoot()`, the commit OpenCode was last activated on), so a policy change reaches
  OpenCode seats at OpenCode's next activation, not at the next call. The switch needs no
  restart on any of the three.
- **Fail-closed:** a parser failure on a command that holds a delete token is a refusal,
  reviewed, never an allow. A failed OpenCode bridge refuses in enforce and passes in shadow.

## What it does not do

- It sees recursive forms only. A plain `rm`, `unlink`, `truncate`, `mv` or a database
  `DELETE` is outside it.
- It cannot tell a right delete from a wrong one inside a store that has an owner: it has
  no notion of a managed store, of a conversation id, or of the command that trims one.
- It never judges product code.
