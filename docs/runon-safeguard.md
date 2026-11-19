# Workflowy run-on tap and optional cleanup

## Status and switches

`plugins/runon-safeguard.ts` is one optional OpenCode plugin. The permanent
**tap is on** and the **ordinary-Sol whole-field cleanup is on** (Dan's choice
over DeepSeek, 11-08). These are the only two switches, beside one another at
the top of that file:

- `TAP_ENABLED = true`: detect on every write; notify the Manager only when a
  flagged field is glue. Short joins alone are captured but stay silent. Never
  rewrite or refuse.
- `CLEANUP_ENABLED = true`: on a detection, ask ordinary GPT-6.2 Sol (xhigh, the
  active ChatGPT-plan login) to return each detected field whole with its missing
  spaces, gate the answer, and send the gated text; set it to `false` to disable
  cleanup. Commit and push, then run `--activate` below.

**The Sol cleanup in one paragraph.** Only fields the detector flags are sent, each
on its own request and all at once. `merge_full_field` (in `runon_detector.py`)
accepts an answer only if it is the original with ASCII spaces inserted and
nothing else changed; any other change (a lost newline, a wrapper, a changed
character) keeps the original. It then rebuilds the field from the original,
keeping only the inserted spaces that fall outside hard atoms (handles, URLs,
emails, UUIDs, paths, mixed hex hashes, snake_case and session ids,
uppercase-digit unit names, numbers, code, YAML keys, Markdown markers) and never
beside existing whitespace. Unlike the earlier DeepSeek route, identifier-shaped
glue (camelCase, slash lists, prose before a colon) stays open: that is where
monsters hide. The flagged write waits for its repair; past 15 minutes, or on any
failure, the original lands once. Measured on the 33-field small-monsters corpus
and the 19-field monster corpus: the gate kept 97% of Sol's inserted spaces,
refused only the one damaged answer, and restored 97% of known missing spaces on
the synthetic set. Live frequency before the 11-08 rule: about 4–7 detections a
day across all programs. The DeepSeek-era measurements below describe the route
this replaced.

**The live proof inserted exactly the three intended spaces and no other change.**
The real-note evaluation below is deliberately not a promise of complete repair.
The run-on-words program owns the upstream instruction, verbosity and context
target fixes. Cleanup activation requires measured reduction of real short joins,
near-zero clean alarms with no wrong clean-text spaces, and modest load. The tap stays on regardless.
Source constants alone are not live proof: the qualification includes a labelled
GPT write, exact readback and its Manager TEST notice receipt after installation.

Leaving this plugin file out of a fresh release leaves the entire interception
feature out. The detector and alert script do nothing unless called. The installer
is copy-only: omitting a repository file does not remove an already installed
copy. To uninstall, also remove `~/.config/opencode/plugins/runon-safeguard.ts`;
or turn both source switches off, commit/push and activate.

## Installation and the one detector

The plugin calls the **same Python module** used by the offline tests, through
one bounded, one-shot JSON stdin/stdout subprocess. There is no TypeScript port,
parity ledger, persistent Python process or history scan. Python 3 needs PyYAML
(already present in this setup); YAML is scanned into tokens, never constructed
into objects or reserialized.

The frozen private vocabulary is a runtime data asset, not repository content:
`~/.local/share/opencode-companion/runon-vocabulary.json`. This installation uses
the pinned snapshot with SHA-256
`4691705112c5f9e27b1baa4a8bbecd4849a12e35a54431dd03bb11e19f45dfd0`.
Provision that asset before activation; keep it while the tap is installed. In
Dan's setup the source is the pinned
`oc-scratch/opencode-companion/runon-safeguard/helper-corpus/vocabulary/vocabulary.json`.
The repository and vocabulary paths are together at the top of the plugin.

```bash
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/restart_oc_server.sh --activate
```

Use a login shell from Windows. The existing throwaway server checks the plugin
before installation. Auto-discovery of `plugins/*.ts` is intentional; no configured
standalone plugin path or `opencode.json` change is needed. This command does not
restart OpenCode, the proxy or the daemon, and only changed config bytes cause a
reload. If a new file fails to hot-load, leave it ready and let the Manager arrange
a normal full process replacement; do not restart running work to make a proof pass.

In the fixed corpus, detection takes about 2 ms median in-process. The deliberately
simpler one-shot Python/vocabulary startup costs about 150 ms per selected write,
not 2 ms. A detector command error or five-second local deadline leaves the source
write unchanged and emits an anomaly warning. Clean writes and normal success
print nothing.

## What is watched

The public OpenCode 2 `execute.before` hook sees complete parsed arguments. Core
executes its returned `event.input`. The hook applies to **every OpenCode model**,
not only GPT; native Claude Code and shell/script writes bypass it.

`selectWrite` explicitly selects newly written text, not every string in a call:

| Surface | Selected text |
|---|---|
| `anchor.point.capture` | Name and content, or every recursive ETCH name/note |
| `node.etch` | Recursive name/note fields, including JSON-stringified nodes |
| `node.edit`, `edit.node` | Name, whole note, `note_replace`, and each `note_edits[].replace` / `newText` |
| `node.append_note`, `node.prepend_note` | The added text only |
| `anchor.dock.create`, `anchor.dock.update` | Topic/name and description/note aliases |
| `anchor.point.extract` | Newly supplied range names, not copied source notes |

Qualified verbs and JSON-stringified params/edits are accepted. Exact searches,
`oldText`, tags, handles, separators, ranges, routing fields and `_nexus` invocation
identity are never repaired. Conflicting aliases or malformed inputs pass through
unchanged; the daemon still owns their validation.

`note_file`, `text_file` and `nodes_file` are read by their **contents**, with strict
UTF-8 and the daemon's newline normalization. Windows drive paths translate to
`/mnt/<drive>/...`. An accepted changed repair uses equivalent inline arguments;
the source file is never edited. Capture preserves the file-stem title and AP
filename convention. An unchanged repair leaves the original file arguments alone.
Unmapped UNC paths and unavailable files are coverage gaps, reported as anomalies,
not permission to block a write. A historical file argument cannot be measured by
rereading a file that may since have changed.

## Prose policy and measurements

The raw survey retains the original ASCII spaces/letters and H1/H2/H3 thresholds,
with unknown runs of at least 10 letters segmented into 2–6 common words. Two-letter
pieces must also be one of the fixed English words `am an as at be by do go he if
in is it me my no of on or so to up us we`, not arbitrary vocabulary scraps. The
live trigger still needs two eligible runs and H1 in either the raw field or
protected prose, or a narrow number/citation adjacency. The frozen vocabulary,
protection masks and density/boundary gates are unchanged.

This narrow segment rule removes the false `th`/`ea`/`tr`/`ic`/`al` candidate for
the ordinary word `theatrical`. The reported note was not wholly clean: it also
contained real prose-to-hash joins, so it correctly still alerts, now pointing at
the real join rather than that word. On the 174-field before/after inventory,
no live trigger changed: all 12 original damaged fields and all four incident
fields still fire, and the 140 clean controls stay silent. One extra pre-fix
value loses a raw H1 flag without changing its already-silent live outcome.
Backticked-only versions of both noisy evidence reports stay silent; inline-code
masking needed no change. Intentionally quoted damaged samples belong in code
spans, but real damaged prose must not be hidden there.

Fenced YAML and unfenced YAML-looking mappings expose **scalar values**: plain,
quoted, flow and block values. Keys, syntax, indentation, escapes, inline code,
non-YAML fences, handles and recognizable opaque identifiers/paths/URLs/hashes
remain unscored. YAML indentation cannot dilute the value-text score. A malformed
YAML region stays protected. The scanner and regular expressions are not an English
oracle: unmarked lowercase identifiers and compounds remain ambiguous. Rare false
alarms may reach cleanup; no larger deterministic language classifier was added.
The frozen known-word set contains historical glue, which is then ignored as a
known word. The Leg 3 audit found 19,639 of its 20,788 long entries traversable
into 2–6 common words when the whole-token path is excluded, but this includes
ordinary words and lowercased identifiers: it is not a count of actual glue.
Dropping the 15,198 splittable non-common entries caught the missed live-proof
field but added one alarm among the 140 clean controls, on legitimate
`representativeness` and `transcribers`. It still trusted the common historical
glue `oldbyteassertionfailure` and `scheduleddesktop`. That candidate was not
installed; the runtime vocabulary and its SHA-256 above are unchanged. An initial
live proof missed familiar glue; the successful proof used verified unseen runs.

The seven damaged Leg 1 fields and 100 native-Claude controls are byte-pinned.
An additional 40 Claude YAML/state fields were selected deterministically, without
scores, from 40 distinct sessions: 25 ConductorState, 11 quick state and four other
fenced-YAML fields. They do not duplicate the original controls. These are control
samples, not estimates of a universal false-positive rate.

| Gate | Severe fields | Mild fields | General Claude alarms | YAML Claude alarms |
|---|---:|---:|---:|---:|
| Raw H1 survey | 4/4 | 0/3 | 1/100 | 0/40 |
| Leg 1 protected gate | 2/4 | 2/3 | 0/100 | 0/40 |
| YAML-aware gate | 4/4 | 3/3 | 0/100 | 0/40 |

The two severe YAML misses are included in the seven, not extra successes. Five
separately pinned run-on-words examples (three wire fields, the post-install prompt
and the indentation-heavy replay) improve from 3/5 to 5/5. The vocabulary matches
that program's frozen snapshot exactly. This is not a reproduction of Leg 1's
discarded original vocabulary or a guarantee of catching every future join.

## How the Manager hears

A detection starts `oc.sh runon_alert` asynchronously, immediately, without waiting
for a model or holding the source write. One alert covers all flagged fields in
that tool call. It includes session, actual model, tool/operation, target, call and
message IDs, and short verbatim excerpts.

Each flagged field carries its trigger class from the detector's own two paths:
**glue** (low space-per-letter density with at least two segmented runs — the
monsters this safeguard exists for) or **short join** (a join alone: one word
glued to a number or handle, such as `--from0`, `at3`, `main2fad9b4` or
`word[ap:ABC123]` — the trivialities Dan does not want messaged). When every
flagged field is a short join, the Manager notice is skipped: the local receipt
records `notice skipped: short joins only`, the script exits 0, and the Anchor
Point capture still lands beneath `[ap:ELHX6D]`. Any glue field, any missing or
unknown class, and every `TEST` label notify exactly as before (Dan's rule,
11-09: a class it cannot determine alerts rather than staying silent).

Doorbells only wake the conversation that armed them; they are not an unsolicited
notice channel. The alert script instead uses the existing Claude host's current
Manager selection (the same last-input/launch ordering as native notices) and one
exact-UUID **steer**, including mid-turn. A lost reply queries that receipt, never
resends. It does not launch, resume, interrupt or automatically repair anything.
If no native Manager is available, delivery is explicitly unknown/failed; there is
no hidden notification queue or claim of delivery to an OpenCode-only Manager.

The compact local receipt lives in
`~/.local/state/opencode-companion/runon-alerts/`. After the notice attempt, an
Anchor Point is captured beneath `[ap:ELHX6D]`. That parent may be moved to a
permanent operational-alert home without changing the plugin. Failed capture does
not prevent the earlier notice. Failed notice remains visible in the local receipt
and anomaly output. This is a best-effort watch, not an exactly-once delivery service.

The fixed 30-minute cohort at 07:41:41–08:11:41 UTC on November 6 contained 144
selected inline writes, 359 fields and five flagged writes (all GPT): about ten
notices/hour at that observed rate, not a forecast. Thirteen historical file or
invalid-input cases were excluded and named. One notice per detected write is
intentionally unthrottled; there is no alarm aggregation machinery to hide recurrence.

A live proof's new text begins `TEST`, so the hook labels both its alert and the
Manager notice as an installation test, explicitly requiring no incident response.

## Optional cleanup and its limits

On a detection, cleanup makes **one stateless DeepSeek V4.1 Flash** call, with all
selected whole text fields and sibling/exact-search context. Its system instruction
is separate from those data fields. It uses the active
OpenRouter key through the public integration API, never a stored key copy or GPT.
One direct HTTPS POST bypasses proxy backoff, so a 429 is not retried. The total
cleanup/validation budget is 30 seconds; the provider fetch is aborted at release.

The public `ctx.generate.text` candidate was not used: the real global stateless
route reported this model unavailable, and its Promise adapter exposes no abort
signal. The small direct request gives an actual cancellable deadline without an
OpenCode change, agent session, retry owner or queue.

The answer is a short list of `{field, run, spaced}` replacements, not rewritten
fields. `field` is a zero-based field index; `run` is exact original text;
`spaced`, with its ASCII spaces removed, must equal that run. Unchanged suggestions
are harmless no-ops. Python inserts the spaces itself at eligible original gaps,
applying a repeated run only to eligible occurrences and leaving protected copies
untouched. Intact opaque tokens may supply matching context around an external
boundary, never an editable interior. All matches use the original fields, not
earlier replacement output.

Each proposal is checked independently. A bad entry is dropped without losing
valid siblings; the bridge returns applied and dropped indices with rejection
reasons. A proposal with several gaps is atomic: all its gaps must be eligible in
an occurrence. Repeated protected copies stay exact. There is no deterministic
space insertion or model retry.

The cleanup mask, **not the detector**, admits a narrow external boundary inside
otherwise opaque-shaped text. A complete number/time/count, version, hash or
digit-bearing uppercase unit/AP name may follow one of these introducers or
record labels (case-insensitive): `at from to is on by in of for with after before
then main HEAD tree commit version unit contract decision result rev revision`.
Examples are `afterU49/U50` → `after U49/U50` and
`from483936d/tree397dc6f` → `from 483936d/tree 397dc6f`. The latter permits the
two external label/hash gaps, not arbitrary slash-separated path segments.
Matching must start outside an existing path/URL and consume the complete atom;
YAML keys and code remain masked. Numeric interiors and `sha256`, `utf8`, `v2`,
`ipv4` and `H1` stay indivisible; snake_case, camelCase and filenames are not
opened up. Embedded Pascal/camel names such as `F1WorkOrder` keep the `WorkOrder`
atom intact, and spaces cannot enter the opening/closing flanks of emphasis.
Other ambiguous protected joins are deliberately still ineligible.
The model decides whether a proposed space belongs; this grammar only admits
locations and cannot prove English semantics.

The existing final validator still checks every original character in order and
permits only ASCII-space insertions at the same eligible gaps. Existing whitespace,
newlines, Markdown delimiters, keys, recognized identifiers, code, handles, paths,
URLs and intact hashes stay exact. This is preservation by construction, not a semantic
proof that the model chose every word boundary correctly. A malformed top-level
answer, refusal, failure, timeout or failed final validation releases the **original
arguments unchanged**, once. Valid list entries still apply when siblings fail;
an empty list or a list with no accepted change is a no-op. Late
results never mutate a released call.

The final production-shape qualification used **39 single-field requests**, no
retries: the same 12 damaged fields, three additional distinct real alert fields,
two clean references, two census identifier false positives, and a fixed score-blind
sample of 20 identifier-heavy Claude controls (12 general, eight YAML).
DeepSeek fully repaired **1 of 15 damaged fields**, improved **12 but left them
incomplete**, and hit the deadline on **two**, forwarding those originals.
No wrong space remained in the final inspected repairs. All **24 clean fields
were byte-identical**, including every forced clean control: zero wrong fields
and zero wrong spaces. Answers were rechecked after the embedded-name/emphasis
protection corrections without making new requests.

The newest real alert, a mostly readable post-mitigation state note, had **43 of
64 review-queue separator points repaired** (the queue includes two ambiguous
technical labels kept intact). The two short-join-heavy alert fields together
had 50 of 82 queue points repaired. The four real incident fields collectively
had 56 of 200 reviewed short-gap points repaired; the older severely glued
Sample Swarm prompt timed out and contributes 101 of the unrepaired points.
These are explicit inspection inventories, not detector counts or a universal
repair rate. Protected path-like glue and missed proposals still remain.

On the 15 damaged requests, median added latency was **9.56 seconds**, maximum
**30 seconds**. Reported cost for the 37 completed qualification calls was
**$0.02741**; possible charges for the two aborted calls are unknown. The fixed
08:58:49–11:28:57 UTC cohort on November 6, after verification of all upstream
fixes, had **642 natural selected GPT writes and two flagged writes** (0.31%),
excluding four labelled tests and 15 historical-file/invalid-input gaps. Both
flags match retained live tap alerts. That is **0.80 cleanup requests/hour** at
the observed workload, not a future ceiling. The newer real short-join note's
call cost $0.00122 and took 12.97 seconds offline. Clean unflagged writes make
no model call.

Dan authorized activation on significant real short-join reduction, near-zero
clean alarms with no wrong clean-text spaces, and modest load. These offline results
meet that incremental bar, **not a zero-junk guarantee**. The 140 frozen Claude controls
still produce zero detector alarms. Apart from the narrow two-letter segment
admission above, the detector, frozen vocabulary, field selection and alert path
are unchanged. Per-field answers, applied/dropped ledgers, remaining-join
inventories, costs and latency receipts are retained under
`runon-safeguard/leg4/` and `leg5/`. No fallback or retry was added.

The no-limit Claude trials reuse all 15 completed Opus damaged answers and add
the 24 clean fields; Sonnet 5.5 high also ran on all 39 fields. Both used fuller
preceding context and the existing Max host, not a per-token route. All final
accepted insertions were inspected; detector silence was not treated as full repair.

| Candidate | Damaged fields, full / partial / deadline original | Correct inserted spaces | Wrong clean changes | Median damaged delay |
|---|---|---:|---|---:|
| DeepSeek, production 30-second budget | 1 / 12 / 2 | 497 | 0 of 24 | 9.56 s |
| Opus 5.5 high, no trial deadline | 1 / 14 / 0 | 1,177 | 0 of 24 | 58.49 s |
| Sonnet 5.5 high, no trial deadline | 1 / 14 / 0 | 1,227 | 0 of 24 | 46.00 s |

Claude improves partial coverage, not the full-repair rate: protected technical
glue still remains. Opus took at least 481.37 seconds on one field; one earlier
elapsed value is only a lower bound. Sonnet's maximum was 180.59 seconds. Clean
no-op medians were 13.95 seconds for Opus and 12.39 seconds for Sonnet. These include
native startup and fuller context, unlike DeepSeek's direct request. The shared
Max meter stayed at a rounded 87%; that is not a per-model quota attribution.
One Sonnet host input produced two native model generations (first thinking-only
refusal, then a completed answer), not a resend by the trial. Exact final-receipt
collection and real generation cost need qualification for a production bridge.

**Production is now ordinary Sol, inline, with a 15-minute deadline** (top of this
page); an after-landing edit remains unbuilt. Inline fits the current invocation owner; an
after-landing edit additionally needs the actual created target, an exact expected
snapshot/conditional update and one owned follow-up receipt so newer work is not
overwritten. Either would replace the cleanup route, not add a second model or
fallback. The bounded samples do not establish a universal clean-error guarantee.

The live-path qualification exposed a payload handoff bug, not a model or validator
failure. A bounded TEST trace showed one DeepSeek response with all three correct
replacements and a valid Python check, but the note still landed unchanged. The
existing Workflowy invocation transport sends its retained `invocation.input`, not
the later core hook argument; that retained payload was still the original. The
cleanup now commits its chosen payload to that same invocation record before
execution, while preserving the original adoption signature, key and transport's
ownership of the current carrier. It adds no wrapper, second send or repair owner.
An integrated test exercises the actual invocation wrapper and Python bridge,
including 404 replay, compatibility-unkeyed calls and hot-load recovery.

After installation with `--activate`, TEST `[ap:RLT1Z3]` landed with `at 20:51:35`,
`main 2fad9b4` and `to-do [ap:MC2MWN]`: exactly three ASCII-space insertions and
every original character unchanged. Cleanup remains **on**. The temporary trace
instrumentation and raw trace were removed after the cause was established;
bounded diagnostic and readback receipts remain under `runon-safeguard/leg5/`.
No OpenCode, proxy or daemon restart was needed.

The immediate tap alert describes the detected original write, not the later
cleanup outcome. Adding that outcome would need delayed or additional notification;
the existing immediate alert is deliberately unchanged. Even when cleanup fails,
the Manager still receives the detection and the original write proceeds once.

Existing keyed invocation recovery is preserved: a cleanup decision,
including a fail-open decision, is memoized under the existing `_nexus` invocation
key across plugin hot loads. The chosen payload is also committed to the existing
transport record, without its carrier. Recovery reuses that exact payload and the current
carrier intent, without a second model call. A conclusive completed tool result
clears the decision; transport errors retain it for the existing owner's recovery.
Process replacement loses both this memory and that owner's key memory. This is
not a history repair ledger, retry queue or second invocation owner. The existing
MCP transport itself is unchanged.

### History and other coverage boundaries

OpenCode persists raw tool arguments **before** this hook. A repair changes
Workflowy execution, not the writer's transcript, forks or restart history. No
history/context repair map, proxy response rewriter or daemon filter is added.
Shell-written records and Python clients bypass the hook. Current Workflowy tools
are direct (`codemode: false`); a code-mode wrapper is not a promised source-code
rewriter. Other providers continue through the same tap without a GPT-only guess.

## Targeted checks

Run in WSL from the worktree; never a full suite for this feature:

```bash
python3 -m pytest scripts/test_runon_detector.py scripts/test_oc_runon_alert.py -q
node --test scripts/test_runon_safeguard.mjs
python3 scripts/runon_detector.py /absolute/report.md --vocabulary /absolute/frozen-vocabulary.json --json
```

The standalone CLI is read-only and silent on clean text without `--json`; hits
are informational and still exit zero. `--bridge` is the plugin's one-shot JSON
interface. The fixed private corpus, selection scripts and receipts remain under
`oc-scratch/opencode-companion/runon-safeguard/`, not in the repository.
