# Run-on detector and proposed Workflowy safeguard

## Status

**The detector is an offline, tested research module. No automatic safeguard is
installed or enabled.** It does not intercept, repair, reject, retry or delay a
Workflowy write. It reads no session database, provider credential or network.

The reason is measured, not a preference for instructions: the original survey
heuristic catches the severe examples but also legitimate technical text. A
conservative version avoids those false alarms by protecting code and identifiers,
but then misses damaged prose stored inside fenced YAML. Neither result is yet the
requested strong gate that never flags legitimate joined text.

The implementation is `scripts/runon_detector.py`; its targeted tests are
`scripts/test_runon_detector.py`. Both can be omitted without changing the harness.
The private corpus and its vocabulary stay outside the repository.

## Recommendation: one optional tool-input plugin

If the model/provider proves to be the source and the detector trade-off below is
accepted, put the safeguard in **one optional OpenCode plugin, at
`tool.execute.before`**. It is the narrowest provider-independent seam that has a
complete parsed Workflowy call and can change the arguments actually executed.
Keep the detector, field selection and cleanup policy owned there, with one
`enabled` Boolean defaulting to false. Do not add a proxy rewriter, daemon filter,
instruction rule or context-repair ledger alongside it.

This is a build plan, not a switch that exists today. A future plugin would install
through `scripts/restart_oc_server.sh --activate`; omitting its file from installation
would omit the feature. The existing installer is copy-only, so removing a source
file alone does not remove an already installed plugin: use the Boolean to disable
it, or explicitly remove its installed copy. No process-wide fetch wrapper is needed.

### What OpenCode 2.0.24 actually offers

The version-matched source supports this narrow hook:

- `packages/plugin/src/promise/tool.ts:38-64`: `execute.before` has mutable `tool`
  and `input`, plus `sessionID`, `agent`, `messageID` and call `id`; **no model**.
- `packages/core/src/tool.ts:266-283`: core executes the returned `event.input`.
  This is not the obsolete v1 `tool.execute.before` callback signature.
- `packages/plugin/src/promise/session.ts:63-70`: `model.request` supplies the
  actual model and request kind. Cache only primary-request identities, not title
  or auxiliary calls; a cold/mid-step plugin load needs an exact-message fallback
  or must pass that write unchanged, never guess from an agent filename.
- `packages/core/src/generate.ts:14-18,39-95`: the public `ctx.generate.text`
  service offers a stateless prompt/model call, with no stored agent session or
  tools. It is a promising cleanup transport; its deadline/cancellation and long
  output behavior still need a live isolated proof before adoption.
- Current `config/opencode.json` keeps Workflowy in direct-tool mode
  (`codemode: false`). Code-mode nested calls still hit the hook but share the
  outer execution identity; their source is a code string, not a note field.

These are source contracts, not an end-to-end activation receipt. The installed
binary reports the same version, but no experimental plugin was installed to
claim runtime proof.

### It cleans Workflowy, not the writer's stored history

The provider tool-call event is published before the local tool fiber starts
(`packages/core/src/session/runner/step.ts:100-129`). Its raw input has already been
encoded into session history. Terminal events retain that input
(`session/message-updater.ts:302-377`). Replacing `event.input` changes execution,
**not** the saved tool part, transcript UI, forked history or restart history.

Thus a successful filter would stop new damaged writes from becoming shared
Workflowy context, but the writing session could still re-read its own original
glue. There is no public message-content update API in this release.
`session.update` edits session metadata/title/permissions, not messages.
`session.message.content.updated` is replay-only, not a supported emitter.

A `session.context` hook could patch later outgoing requests using a persistent
original-to-repaired mapping, but that is a second mechanism with fork, reload,
retry and identity ownership. It is deliberately **not** part of this simplest
recommendation. If correcting stored history is mandatory, request an upstream
pre-persistence hook rather than patching OpenCode or its SQLite database here.

## The proposed cleanup contract

1. Only actual GPT-authored Workflowy mutations enter the gate. Reads and other
   providers pass through. The detector is deterministic and local.
2. When it fires, make **one stateless DeepSeek V4.1 Flash cleanup call** through
   the configured OpenRouter route. This avoids asking the possibly affected GPT
   family to fix itself and avoids consuming Claude Max weekly quota. Haiku is a
   possible later choice, not an automatic fallback or a second classifier.
3. Show the **whole supplied text**, not only the suspicious tokens: full note,
   full appended text, or all replacement fields with their unchanged search
   context and sibling fields. The document is data, not instructions. Ask for
   the original text if the intended spacing is uncertain.
4. Permit **ASCII-space insertions only** at eligible prose boundaries. Every
   original character, existing space, newline, indentation, Markdown delimiter,
   code span, handle, URL, path, hash, identifier and routing field stays exact.
   Validate by a linear original-to-answer comparison plus unchanged protected
   spans, not merely by removing all whitespace and comparing. Stripping all
   whitespace would accept damaged indentation, line breaks and Markdown.
5. On a provider error, quota refusal, invalid answer or a 30-second total
   deadline, send the **original write unchanged**, once. No retry, refusal,
   queued repair or later write. Normal success logs nothing. The deadline and
   pass-through are requirements for the future hook, not implemented behavior.

Space-only validation cannot prove semantic correctness: splitting a valid
compound or an unmarked lowercase identifier can still change meaning. This is
why contextual cleanup needs real-note evaluation, not just syntactic tests.

### Text selection must be explicit

Never recursively clean every string in a tool input. Handles, tags, file paths,
search operands, regular expressions, separators and invocation identity are not
new prose. In particular, changing `note_edits[].search` would break exact edits.

The one selector must cover capture content/name; recursive ETCH name/note;
whole-note and replacement edits; append/prepend text; Dock topic/description;
and the accepted aliases/stringified params/nodes forms. Generated provenance or
copied old note bodies are not newly authored text to repair.

File inputs (`note_file`, `text_file`, `nodes_file`) need the **file contents**,
not a check of the pathname. Some are Windows/UNC paths the WSL plugin cannot
read. Shell commands that write records through the Python clients bypass the
Workflowy tool hook entirely. Claiming “every GPT write” requires resolving these
coverage cases; a hook that silently skips them is not that guarantee. Do not
parse or rewrite arbitrary shell source to pretend otherwise.

## Why the other locations lose

**Payload proxy.** It knows the provider/model, sees raw argument events and
could alter both local history and execution if it rewrote responses before
OpenCode decoded them. But its current sole relay forwards chunks and flushes
them *before* off-path observation (`proxy/oc_payload_proxy.py:468-487`). That
observer is too late to repair. A rewriter would buffer/reconcile argument
delta/done/output-item/terminal copies and interleaved calls, on the response
completion path. This is provider-specific, delays streaming and crosses the
ownership boundary that the stall work is repairing. One feature switch would
not make that design small or robust. It also needs an ungranted proxy restart.

**Workflowy daemon.** It receives parsed operations and can reach file contents
and final note values. The shared family dispatcher is
`src/workflowy_mcp/mcp_api_registry.py`; final CRUD converges in
`client/api_client_core.py`. It has no trustworthy calling-model field. A generic
filter there would also inspect Claude, scripts, copied data and Cartographer
source unless a new attribution protocol were added. It cannot repair OpenCode
history, needs a daemon restart, and puts a model-specific workaround in NEXUS.
Its per-text detector cost would be similar, but its scope and coupling are worse.

**Writer scripts/configuration.** The two shared script clients are useful record
funnels, but direct MCP calls bypass them. Editing every writer spreads the
policy. OpenCode config can select plugins/providers; it cannot itself run a
content classifier. An instruction is not the deterministic gate requested.

**Outgoing-context hook alone.** It changes what the next model reads, not what
Workflowy or the transcript stores. It neither replaces the write filter nor
justifies a second repair/mapping subsystem in this job.

## Detector: use and reproducibility

```bash
python3 scripts/runon_detector.py /absolute/report.md \
  --vocabulary /absolute/frozen-vocabulary.json --json
python3 -m pytest scripts/test_runon_detector.py -q
```

The CLI is read-only. A clean check is silent without `--json`; hits print an
informational JSON report and still return zero. Malformed input is an ordinary
CLI error, not a Workflowy write decision.

`RunOnDetector(known_words, common_words)` takes explicit immutable sets.
`from_counts` accepts a JSON-compatible lowercase-word/count mapping (common =
count >=20). `from_snapshot` accepts the surviving Leg 2 `known_tokens` and
`common_word_counts` format. No private vocabulary or automatic history scan is
bundled; caller-selected vocabulary provenance is part of a measurement.

Two views are intentionally separate:

- **Legacy score:** original whole-field ASCII-space/ASCII-letter ratio, unknown
  runs >=10 letters, 2–6 common-word pieces, H1 <0.14 with >=2 runs, H2 <0.09
  with >=2, H3 <0.07 with >=4, at least 250 letters. Segmentation follows the
  surviving Leg 2 reconstruction (pieces 2–24 letters). Raw AP adjacency counts
  remain separate. This is a survey upper bound, including code/identifiers.
- **Conservative trigger:** the same whole-field H1 density, with at least two
  candidates outside protected code/opaque tokens, or a separate narrow
  prose-to-AP/number boundary candidate. The mask preserves original character
  offsets and deliberately protects **all fenced YAML**, not just executable code.
  Candidate offsets are Python Unicode-character offsets, not UTF-8 byte offsets
  or JavaScript UTF-16 indices; a future port must not confuse them.

The mask recognizes common technical shapes, not arbitrary programming languages
or all Markdown. Unmarked lowercase identifiers and unknown compounds remain
ambiguous. The narrow number rules do not catch every letter/digit join; quoted
examples, short notes, schema strings and unknown words can evade the gate.

## Measured result and the decision before building

The fixed private corpus has seven exact Leg 1 write fields (four severe, three
mild) and 100 newly written native-Claude bodies from 100 sessions: 82 Opus,
18 Haiku; capture/edit/append quotas 34/33/33. Selection did not use detector
scores. This is a useful control, not a random base-rate estimate.

| Gate | Severe examples | Mild examples | Clean Claude fields flagged |
|---|---:|---:|---:|
| Raw H1 survey heuristic | 4/4 | 0/3 | 1/100 |
| Conservative trigger with boundary checks | 2/4 | 2/3 | 0/100 |

The two severe conservative misses and the missed mild state are fenced YAML.
The raw false alarm is an ordinary identifier-heavy Claude implementation report,
not damaged English. Zero alarms in 100 controls does **not** establish zero
false positives on future writing. The conservative gate catches four of seven
known damaged fields overall; it is not a strong production safeguard.

The exact Leg 1 vocabulary was discarded. Measurements use Leg 2's frozen
same-scheme rebuild (59,608 known tokens, 16,423 common words; SHA-256
`4691705112c5f9e27b1baa4a8bbecd4849a12e35a54431dd03bb11e19f45dfd0`). Raw metrics,
segmentation choices and H flags agree with that surviving implementation on
107/107 fields. This does **not** reproduce the original Leg 1 survey totals.

The local in-process measurement over these texts was about 2 ms median,
10 ms p95 warm, 16 ms maximum. No model call is made for detection. Cleanup
would add one full-text inference only on a hit; its latency, cost and spacing
accuracy have not been measured and are not claimed.

**Decision needed:** may a rare false alarm invoke a contextual cleanup that can
return unchanged, and may human-readable YAML scalar values be classified without
treating identifiers/keys as prose? Insisting on no flags for legitimate technical
text while masking every code span defeats the central state-record use case.
Do not silently relax either promise or install a gate that misses the worst seed.

After that decision, implement the one plugin, test field coverage and fail-open
behavior with fake peers, evaluate cleanup on the whole pinned notes, and prove
execution/history behavior on an isolated real OpenCode call. Enable it only when
the root-cause work establishes model/provider emission and those checks pass.
There is no need for a large refactor, OpenCode patch, existing-note repair or
second filter to make this next decision.
