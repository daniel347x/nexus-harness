# Conductor load forms

P1 supplies pure policy and source-selection interfaces for the locked U3 contract
[ap:1AJIEE], sections 6.7–6.8. The canonical inventory is
`config/conductor_loads.json`; its provenance records the opening decision
[ap:PMDZD7], selector corrections [ap:DTQY8P], and resident-set acceptance
[ap:8VCTTT]. This file describes the interface, not another doctrine authority.

## Pure interfaces

`scripts/conductor_fork_policy.py` exposes `parse_on_return`, `select_fork` and
`select_fork_level`. Supply the established U2 episode's `current` outcome fields,
the exact U1 `job` key and stored `on_return`, the measured base `context`
(`fraction`, or `used` and true `window`, with its observation basis), and an
`output_size` observation (`metric: subtree_utf8_bytes`, `bytes`, basis and time).
The caller supplies `adopted`, `provider_installed`, and any existing base-owned
exclusion. A scoped policy requires the existing policy reader's
`policy_selection: {established, applies, scope, value}`; this module never guesses
scope. Model `variants` are the supplied supported ladder, in ascending order.
These functions return facts; they neither write a normalized policy nor perform
native admission.

`scripts/conductor_loads.py` exposes:

- `profile_selectors`: exact `non_relay` or `running_relay` sources, plus INIT's
  unchanged titles-only peeks and a generated-card marker. `init_model_page` is
  the result of INIT's existing *Your model* rule, not a new choice by this module.
  The manifest's finite `choices` entries expand to ordinary version 1 source
  selectors. A live relay or unresolved stopped series selects the second
  profile; completed history does not.
- `select_chunk`: every matching rule's additions, in order, never first match
  only. `wake`, `act`, returning `seats`/`role`/`stands_for`, the hint's explicit
  role, and the finite typed predicates select reading, not the next job.
  Structured `policy`, `original_job`, `semantic_state` and `current` fields can
  supply facts; explicit adapter-projected facts remain available. A missing
  same-kind precedent supplies the first-kind schema read.
- `resolve_selector`: exact source spans and UTF-8 text, with source identity,
  digest, revision/modified time, inclusive line boundaries and evidence.
  Source records use `text`, optional `identity`, and `revision_or_modified`;
  guarded/incomplete text is not a complete source. File records additionally
  name the consumed `commit`; excerpts retain the supplied or computed Git blob.
- `summary_card`: projected current rows, rule text, field selectors and source
  inventory. It accepts canonical source records and separate heading inventories;
  it does not fetch whole recipes to discover headings. `named_human_clauses`
  limits the human shelf to explicitly named handles. `named_outside_clauses`
  carries only the recorded title, handle and policy condition.
- `resident_set`: the named `decision_pmdzd7` addition **beside**, not inside, the
  two profiles. Relay returns name whole relay guidance and SERIES; audit returns
  name whole AUDIT and IMPLEMENTATION. Exact-version previous-job and
  decision/audit bodies are instance inputs, not fixed pages or presumed fresh-base
  contents.

## Bindings and residency

`bindings` carries only the manifest's closed recorded-pointer vocabulary. A
binding value is a handle or an ordered source-pointer list. `provided` preserves
an explicitly supplied note, section, subtree or line-window boundary; it never
discovers a relevant section. Role and clause rows can also be resolved from
canonical tables using recorded role enums and `named_clauses`. Their actual
paired guidance enters `target_guidance`, whole. Recipe-kind mappings live in
the manifest. No role manual is loaded by this projection.

`decision_inventory` unions the adapter's recorded `decision_inputs`: policy,
adoption, contract locks, last decision, unabsorbed chronology and live semantic
sources. The existing accepted-frontier owner supplies the chronology; this
module creates no second frontier algorithm or historical crawl. DECISION
locators select whole notes. The live adapter remains responsible for supplying
the full baton, actual registry Briefs, quick-state adaptation and pinned bars.

With `sources` absent, `select_chunk` reports `resolution: selectors_only`; it
does not claim completed reads. With source records supplied, `requirements` keeps
the logical spans and `delivery` contains their ordered, deduplicated remainder.
Only exact source/version/span witness strings from actual base inventory may be
passed as `retained`. An id, card entry, stale version, or earlier fork read is not
residency. Partial extracts cannot discharge another page's whole-note duty;
only the two contract-named pages permit a source-complete retained/body union.
Source gaps and focused self-fetch needs remain visible, without a new refusal,
completeness seat, token ceiling or attestation.

The publication marker has adjacent mapped-boundary and tether rules, rather than
unconditionally loading both pages. The running-relay profile's declarative
allocator-group addition carries its allocator section even for a program-level
allocator wake. Explicitly bound project procedures are instance inputs, never
unnamed procedures inferred from prose.

## Startup, packets and the lane-2 command

`startup_material` is an adopted fresh base's §6.7 startup: the selected
profile's bodies in profile order (each source span once), the generated card,
INIT's substitution line and its two titles-only peeks, and an `inventory`: each
standing entry's exact witness by source and selector, the baton's and the
card's. `packet_material` compares that recorded inventory with the current
profile for a fork's packet: the baton is identified by its inherited whole-copy
witness or sent whole with prior and current witnesses; unchanged standing
bodies and the card stay inherited; a changed, new or withdrawn standing source
(the card included) is an identified complete replacement; then §6.8's act
chunk, with resident spans and this packet's own replacements subtracted. An
unrecorded inventory presumes nothing resident: the baton goes whole, standing
sources go as references with their current witnesses, and the chunk subtracts
nothing. `chunk_text` renders a chunk the same way for a packet and for lane 2.

`packet_material` compares a caller-supplied base inventory with the current
profile when assembling a fork packet: the baton is identified by its inherited
whole-copy witness or sent whole with prior and current witnesses; unchanged
standing bodies and the card stay inherited; a changed, new or withdrawn standing
source (the card included) is an identified complete replacement; then §6.8's act
chunk, with resident spans and this packet's own replacements subtracted. An
unrecorded inventory presumes nothing resident: the baton goes whole, standing
sources go as references with their current witnesses, and the chunk subtracts
nothing. `chunk_text` renders a chunk the same way for a packet and for lane 2.
Neither `conductor_loads.py` nor `oc_conductor_loads.py` opens the engine store
or scrapes baton, policy or tenure state.

`oc.sh conductor_loads summary PROGRAM [--context-file ABSOLUTE_JSON_PATH] [--part N --material-sha256 DIGEST] [--json] [--init-model-page HANDLE] [--running-relay]`
prints the §6.7 startup material from explicit CLI/file inputs (`--init-model-page`
supplies INIT's model rule; `--running-relay` selects the second profile;
`--context-file` supplies explicit program pointers such as `policy_source`,
`state_source`, `policy`, `purpose_sources`, `registry_row`, `decision_inputs`,
and `bindings`); `--json` adds the inventory. It prints in parts
(`startup_parts`), each small enough to arrive whole in one tool result its
runtime shows inline (Claude Code's 30,000 characters, the OpenCode guard's
51,200 bytes): `--part N` prints part N (default 1), and every part but the last
ends with the exact command for the next. The parts together are the whole
material; nothing is capped. Part 1 saves its assembled snapshot under
`~/.local/state/opencode-companion/conductor-loads/MATERIAL_SHA256.json`.
The next-part command carries that full digest as `--material-sha256`; later
parts read the snapshot without re-reading Workflowy. If it is missing, the
command exits 2 and tells the caller to start at `--part 1`, never substituting
newer live material into the series. `oc.sh conductor_loads chunk PROGRAM
--context-file ABSOLUTE_JSON_PATH [--json]` prints one §6.8 act chunk for the
act context in the file (optionally with `retained` witnesses); off, lane 2 and
an unknown act use this same command and keep reading live. Apart from the local
startup snapshot under `~/.local/state/opencode-companion/conductor-loads/`,
both commands only read Workflowy and the checkout from explicit inputs: no
engine-store write, no start, no program-record write, no adoption, no refusal
and no cap. Nothing in startup, packets or this command calls `resident_set`:
the named resident-set addition stays separate and open.
