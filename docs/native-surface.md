# The native surface inventory

`config/native_surface.toml` is the one reviewed record of what this harness knows about the three runtimes it runs
(Claude Code, Antigravity, OpenCode) and about itself: the environment names each runtime may set, the names each
service may take from its starter or adds at its own start, the WSL `PATH` tails a built `PATH` appends, and — as
later legs fill them — the frame types, subtypes, hook events, tool names and flags the readers and checks know.

`scripts/native_surface.py` reads it (standard library only, once per process at import) and answers every question
about it: `known(runtime, surface, name)`, `names(runtime, surface, status)`, `env_runtime(name)`,
`service(name)`, `path_config()`, `revision()`. A file that does not parse, or whose `schema` is not 1, raises
`InventoryError`: a bad commit of the same class as a syntax error in a module. A running process is not affected
(it loaded its own copy at its start); `scripts/test_native_surface.py` parses the real file at every commit, and a
restart checks it before it stops anything (`scripts/service_env.py --check --service NAME`).

## The format

```toml
schema = 1

[runtime.claude]            # a runtime, and the prefixes of every name it may set in its own processes and shells
env_prefixes = ["CLAUDE", "ANTHROPIC_", "ENABLE_", "DISABLE_"]

[path]                      # WSL-only PATH tails appended after the manager's PATH; existing directories only
wsl_system_tail = ["/usr/lib/wsl/lib", "/mnt/c/WINDOWS/system32"]
windows_user_tail = ["AppData/Local/Microsoft/WindowsApps"]   # relative; resolved at build time, never hardcoded

[service.claude-host]       # what a service may take from its starter, and what its own start adds
starter = ["TERM", "DISPLAY", "OC_CLAUDE_HOST_SOCKET"]
own = []
[service.claude-host.why]   # one reason per name that is not self-evident
OC_CLAUDE_HOST_SOCKET = "a scratch host's socket; never set for the live host"

[surface.claude.env]        # one entry per native item, keyed by its exact name
CLAUDECODE = { status = "session" }
plan_updated = { status = "ignored", version = "2.1.340", why = "a status notice that carries no input, result or work" }
```

`status` is one of four words: `consumed` (the code reads it; `consumer` names where, `file::symbol`), `ignored`
(seen and deliberately not read; `why` is required), `session` (an environment name a runtime sets for one session:
dropped from every child and never passed to a service), `set` (a name the launch itself sets). An entry means: the
code on this commit handles this item correctly as declared. A name whose handling needs new code gets its entry in
the commit that brings the code. There is no pattern matching inside a surface: `known` is an exact, case-sensitive
entry, and its absence is an unknown that nothing refuses.

## How to review an item

To review an item is to commit an entry to `config/native_surface.toml` on `main`, with its reason. The entry may say
`ignored`. There is no separate acknowledgement record, and no model edits the inventory.

- `oc.sh native status [--json]` — every open item, each judged from its own source at every look: a service holding a
  name its declaration does not account for (`service`), an inventory that does not load (`inventory`), and, from
  their legs, unknown names, consumed names a binary lost, a full register and binaries without a conclusive verdict.
- `oc.sh native probe [--json]` — what the calling shell holds that nothing accounts for, by name only. It is how a
  new marker with no known prefix is found.
- `oc.sh native review RUNTIME` (from its leg) — writes one evidence packet beside the verdict and prints the fixed
  prompt below with the packet's path. The Manager on duty runs it as a quick job when the tell names unclassified
  items.

Nothing is blocked while an item is open: names are dropped, sessions are collected, and the item stays in the App
and is told again once a day.

## Fixed review prompt

```text
You are reviewing one runtime's native-surface evidence packet, read-only.

Read the evidence packet at the path given above, in full: each unclassified item with the binary text or source lines
around it, the inventory section it touches, and the two versions and hashes. Then read the repo code the packet cites
and `config/native_surface.toml` on this checkout, and decide for each item:

1. `status` — `consumed` (the code reads it; name the consumer as `file::symbol`), `ignored` (seen, deliberately not
   read; give a `why`), `session` (an environment name a runtime sets for one session), or `set` (a name a launch
   itself sets). Say how you know: the code path, the packet's text, or both.
2. The exact TOML entry to commit: the full `[surface.<runtime>.<surface>]` table header and the one line for the
   item, with `status`, `consumer`/`why`/`version` where they apply. Quote it so it can be pasted into the file.
3. What the item means if nobody acts: whether anything is refused, delayed or lost, and what stays merely unknown.

If the packet's evidence is not enough to classify an item, say so for that item and name the exact question and the
command or file that would answer it — never guess.

Make zero file edits: no writes, no commits, no configuration changes, and do not touch Workflowy. Your whole output
is the classification and the entries, one short block per item.
```
