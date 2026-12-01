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

P1 has no material CLI, packet-delivery adapter, native start, engine action,
engine-store write or adoption-setting change. Those integrations belong to later
gates. Installing these pure modules starts nothing and opts no program in.
