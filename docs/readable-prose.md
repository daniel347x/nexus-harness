# Readable GPT prose

`plugins/readable-prose.ts` adds a strong writer instruction and a late reminder
to GPT primary requests on OpenAI, and selects `textVerbosity: "medium"` through
OpenCode's public `session.context` hook. Scope is provider `openai` in the
catalog's GPT text families (falling back to the configured OpenAI GPT ids when
catalog metadata is absent): the OpenRouter GPT twins (the `*-or` agents, provider
`openrouter`) are not covered yet. Dan reads the
technical record too: YAML/JSON prose values, status, evidence and handoffs need
normal word spacing, not compressed strings of labels. Brevity means fewer words.

The rule explicitly keeps opaque identifiers, code, paths, schema keys, required
verbatim quotations and search/match strings exact. It tells writers not to copy
damaged spacing when carrying facts forward: all prose in a full replacement note
is new output, including unchanged facts. It requires a draft word-boundary audit,
including long letter runs and word/number/reference seams, without splitting
legitimate technical atoms or requesting extra output. This does not authorize a
repair pass over other records. The plugin never changes stored history,
original message content, tool arguments or responses; it has no
HTTP, execution or completion hook, formatter, validator, refusal or logging.
The separate verbosity callback replaces the options object, changing only
`textVerbosity`. This is the GPT primary-request policy, overriding OpenCode's
built-in `low` default (and any other value on that prepared primary request), not
a global provider/config reload. Auxiliary title/generate/compaction calls and
other providers keep their own verbosity. Reasoning effort and tool definitions
are unchanged.
It appends a new system part and inserts a separate user-message reminder
immediately before the latest user turn in the prepared message list, matching
the tested placement. Original messages retain their objects and bytes, including
any later assistant/tool exchanges; nothing is persisted to the conversation.
Both additions are idempotent if preparation sees the same lists again. With no
user turn, no reminder is inserted. Changing the rule changes the provider's
instruction prefix and can cause one prompt-cache miss; the new prefix is stable
afterwards. Other providers are unchanged.

Install with `bash scripts/restart_oc_server.sh --activate`: the normal throwaway
server check precedes installation. No OpenCode process restart is needed. The
hook is selected on each prepared primary call, so an existing long conversation
can receive the instruction without a new session. Verify the installed bytes
and a new request before claiming activation. See [server-lifecycle.md](server-lifecycle.md).

This is an emission-side mitigation, not a claim that a provider/model bug has
been eliminated. Production argument captures showed glued text already on the
OpenAI wire. Representative long-context replay reduced severe glue with an
explicit prose instruction, while shorter probes and a context-salting experiment
did not reproduce it reliably. On one frozen hard writing task at nominal 70%
context (provider input about 68.9%), the pooled current rule produced five-word
monsters in 11 of 36 replies, versus none of 36 for the strong rule plus reminder.
That is evidence of reduction, not proof of zero risk or a universally safe
context threshold. Short label/number joins can remain; keep that limitation
visible rather than calling every new note perfect. Optional
diagnostic capture is documented in [raw-argument-capture.md](raw-argument-capture.md).

Targeted offline check: `node --test scripts/test_readable_prose.mjs`.

## GPT context targets

The single GPT row in `plugins/context-status.ts` advises primary sessions to
hand off at 65%, Conductors at 70%, and workers to land by 70% of their real window
(566,800 and 610,400 tokens on the 872K plan window). `oc_common.context_profile`, seat resume
and the Claude host read that same table; there is no second GPT target constant.
Conductor targets are separate from primary/worker targets; explicit argument/launch target overrides win.
These are advisory targets: finish the coherent piece in hand, not a new refusal,
context truncation or forced compaction.

Lower context alone did not cure the frozen writing task, even at 45%: the writer
instruction, the late reminder and medium verbosity are what remove the long glued
runs. With the strong rule and reminder, the frozen task at nominal 70% (provider
input about 68.9%) produced no five-word monster in 36 replies, against 11 of 36
under the previous rule. Shorter joins remain possible. This is not a hard safe
boundary or a claim that a provider/model emission bug is eliminated.

Install through the same `--activate` command. The tool's profile table hot-loads
for existing sessions; script callers read it from disk. The Claude host loads role-selection
code at startup (`oc.sh claude_restart --warm`), then reads the table on every report.
A session already given an explicit launch target keeps that override. Existing history is never trimmed.
Targeted check: `bash scripts/run_tests.sh scripts/test_context_profiles.py` (also
executes the actual TypeScript tool tests).
