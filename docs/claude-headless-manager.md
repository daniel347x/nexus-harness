# Headless native Manager — U04 prompt composition and launcher

This is the pane-independent Manager seat's operator surface: a deterministic **body-only Manager
prompt** for the persistent Claude host, and a **thin launcher** that asks an already-running host to
launch or resume one native Manager session. It composes text and submits one exact host request; it
runs no inference, starts no process of its own, sends no message and installs nothing global. Pane
viewing/Send remain U05/U06. U04's host now provides correlated `interrupt`, `set_model`,
`apply_flag_settings`/`apply_effort` and `get_settings` with native applied readback; see
[host contracts](claude-headless-host.md). Launch alone never starts a model turn.

## The composed prompt

Source: `agents/agent/manager.md` — the body below its YAML frontmatter is the whole Manager system
prompt. `scripts/claude_headless/manager.py::compose_manager_prompt` produces the native version:

* **Body only.** The frontmatter (`description`, `mode`, `model`, `permissions`) is removed, so no
  OpenCode agent metadata reaches a native prompt.
* **Native mechanics.** Five exact doctrine passages that described OpenCode-only mechanics are
  replaced (each anchor must match exactly once, or composition refuses): the native Workflowy tool
  names and native connection reporting; the `context_status` claim (no native context meter is
  qualified yet, and nothing may be fabricated); OpenCode's oversized-output stub and `read` limits
  (Claude Code's own Read limit and saved-result handling instead); and OpenCode's `grep`/`glob`
  tool descriptions (Claude Code's own Grep and Glob).
* **Native runtime section.** An adapted closing section derived from the generic WSL manager
  guidance, with its terminal-only directions removed: no `/context`, no Remote Control, no pane
  history page. It keeps the OpenCode `oc.sh` dispatch bridge (conductor/worker dispatch — the
   `fresh` / `scouted` routes from this Manager; OpenCode `fork` still needs an OpenCode source) and states explicitly that a native Claude
  session UUID (`cc-…`) or native transcript id never goes through OpenCode's fuzzy `ses_`
  resolvers, and that OpenCode never drives, resumes or forks the native conversation.
* **Everything else is the source doctrine, unchanged** — the Manager role, the Workflowy doctrine,
  the Toolkit and initiative, the guardrails — verified by tests that recompose the source body with
  only the declared overrides and by a doctrine-line survival check.

The composer returns the text plus its evidence: `source_path`, `source_sha256` (the doctrine file's
bytes), `prompt_sha256` (the composed text's bytes), `bytes`, and the applied override names.
Composition is deterministic and fail-closed: doctrine drift (a missing override anchor or missing
frontmatter) refuses loudly instead of silently composing a stale prompt.

## Commands

From WSL (stdlib Python only; the host socket is a POSIX Unix socket; from a Windows shell, prefix
with `wsl bash -lc "…"`):

```sh
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_host.sh start
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_manager_headless.sh prepare
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_manager_headless.sh launch \
  --model claude-opus-5-5 --effort high
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_manager_headless.sh resume \
  --uuid 3ae84e1e-0d58-47d4-97a9-6111eba2a11d
```

* **`prepare [--out FILE]`** — compose and print `source_sha256`, `prompt_sha256` and `bytes`;
  optionally write the prompt privately (0600 on POSIX). No host call, no process, no inference.
  Use it to pin or review a prompt revision before launching, and as the prompt-hash evidence for
  later units (e.g. native context qualification).
* **`launch --model M --effort E [--uuid U] [--cwd DIR] [--agent A] [--program P]
  [--socket-handle S] [--parent P] [--workflowy-url URL]`** — compose, then exactly one host
  `launch` with `role: Manager` and `resume: false`. Model and effort are required and explicit; a
  fresh canonical UUID is allocated unless `--uuid` gives an exact one (canonical or `cc-…`;
  prefixes, short forms and other spellings are refused). `--cwd` defaults to the manager-sessions
  folder; the provenance flags are optional. The launch is asynchronous: the host returns its
  registered record (`state: launching`/`initializing`) — readiness is read with
  `claude_host.sh call state`, never assumed from this command's exit.
* **`resume --uuid U`** — read host state for the host-owned UUID, then exactly one host `launch`
  with `resume: true`. The exact stored prompt snapshot (`prompt.md`, verified against the record's
  `prompt_sha256`) and the stored `cwd`/model/effort/role/provenance are used; nothing is
  recomposed, `--model`/`--effort` are not accepted and the endpoint is not overridden — the stored
  configuration governs, and the host itself refuses a resume whose regenerated snapshots no longer
  match the stored ones.

**Nothing is sent.** A turn is a separate explicit host action (`send`) with an exact message UUID
and generation. The launcher never sends, never re-sends and never answers for Dan, and every
success payload says `"sent": false`.

## Limitations and what is not claimed

* **Controls are host operations, not launcher flags:** `interrupt`, `set_model`, `apply_effort`,
  `apply_flag_settings` and `get_settings` have durable correlated receipts. Requested choices
  are never substituted for native `get_settings.applied` proof; a mismatch/pending operation blocks Send.
* **No context:** native context measurement is not qualified; the composed prompt neither claims a
  context tool nor carries a `/context` terminal direction.
* **No pane, no seats:** U05/U06 own the viewer/Send; no program/registry wiring is added here.
* **Nothing global:** the host writes only its private per-run state; the Max login, global Claude
  settings and OpenCode stay untouched. `map.refresh`, restarts and global settings are never this
  tool's job.
* **A live host is required** for `launch`/`resume`; an unreachable socket fails with a transport
  message and exit 1. `prepare` needs no host at all.

## Verification (offline, no inference)

```sh
PYTHONDONTWRITEBYTECODE=1 /mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/.venv-wsl/bin/python -m pytest scripts/test_claude_headless_manager.py -q -p no:cacheprovider
```

The tests read the real doctrine file, exercise the launcher only through a recording fake client
and its pure builders, and start no process. They assert: no frontmatter; the composed body is the
source body with only the declared overrides; key doctrine lines survive; no terminal/Cockpit tokens
(`tmux`, `TUI`, `Arm`, `Release`, `Remote Control`, `/context`); no fabricated `context_status`; the
native names and the intact `oc.sh` bridge with the no-native-UUID-fork rule; both hashes and the
override manifest; drift refusal; that `launch` requires model/effort and calls only `launch`;
that `resume` uses the stored snapshot (and refuses a changed one or a non-Manager record) and never
substitutes today's prompt; that nothing ever calls `send`; and that `prepare` writes the prompt
without any host call. The file also passes on Windows Python (no POSIX imports), so the normal
Windows suite can collect it.
