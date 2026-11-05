# Conversation contract fixtures (C13)

These are **invented fixture records**, not exports from Dan's conversations or Library.
`manifest.json` fixes the seed, four source projections, realistic row/accounting sizes,
Library sizes and memory-scale inputs. `traces.json` is the common action vocabulary and
the required fault matrix. The generator and transport are `../../conversation-harness.cjs`.

## Owners and execution

- `makeScaleFixture` creates native-shaped input records and distinct source/session/view
  identities. It does not implement paging, retention, row projection or rounds.
- `makeReader` supplies a **protocol page slice** and an isolated in-memory fixture Library.
  A request's response is snapshotted when it is issued; a held ACK can already have committed.
  `plan`, `release`, `renew` and `change` schedule faults and source data changes. Unknown
  routes and nonfixture origins throw: there is no network fallback.
- `makeClock` is a deterministic scheduler with explicit advancement and microtask checkpoints.
  Actual browser layout checks inject real-frame clock adapters and record the environment;
  those timings are not labelled deterministic-clock timings.
- `runTrace` dispatches the same actions to device adapters. `await:false` plus `join` permits
  actual overlap. An `expect` contains explicit observed facts, not a mirrored algorithm's answer.
- `observePresenter` reads snapshots from the real state/DOM adapters and checks exact row
  identities, words, coverage and other explicit expectations. It rejects missing/disconnected
  rows, changed conversations and errors represented as successful empty results.

The browser adapter loads the **actual** `index.html` with its **actual sessions iframe**,
and `m.html` (including the actual phone Programs sidebar in the smoke trace). It executes
each production script's exact bytes. IO, storage, clocks and test limits are injected;
no production source text is rewritten. Optional C13 dependencies are supplied as the
`conversationDependencies` property of the actual `sessions.js`/`m.js` script element:
`{reader: {fetch}, clock, limits, observe(api)}`. Desktop's existing `create` also accepts
these as its second argument. With no dependencies the shipped browser clocks, transport,
2,000-row/16-MiB desktop window and 80-prose phone tail remain unchanged.

The native transcript (`host-replay`) protocol starts a no-cursor read at row 0, matching
`ClaudeReader.events`; the other three readers default to their tail. Its scale baseline
captures that first useful chronological page immediately after the initial read (before
the generic settle delay can include a later Following page), then uses the actual presenter's Show near
the end to prepare the unloaded return bridge. It never fabricates a tail response for a
native first-page request or counts a Show that did not land as retained-load success.
The OpenCode scale cases hold `/api/opencode/programs` on its actual desktop-sidebar or
phone-page request owner, not an unrelated Claude inventory request or an idle lazy frame. Both selected
conversations must publish their real rows while that source inventory is still held.
Native phone Latest records both its API return and the unchanged Following path through
the actual source end. A partial API-return row set is not a completed-Latest retention
pass or an end-latency measurement; the retained observer evidence distinguishes them.

`conversation-harness` and `conversation-faults` are registered in the existing browser
runner. `conversation-baseline-SOURCE-ROWS` runs one source/scale measurement in its own
fresh Chrome profile (SOURCE: host-stored, host-replay, opencode, history; ROWS: 531, 965,
1290). Separate cases retain evidence independently instead of losing an entire long batch
to the test driver's observation budget. `conversation-device` boots the actual phone page
at top level for native viewport/keyboard observations, with the same invented data and
closed transport. Run selected suites with:

```sh
python3 transcription-pane/tests/run_browser_checks.py --real-time-markdown --receipt-dir /absolute/external/receipt --suite conversation-harness --suite conversation-faults
python3 transcription-pane/tests/run_browser_checks.py --real-time-markdown --receipt-dir /absolute/external/receipt --suite conversation-baseline-host-stored-531
node --test transcription-pane/tests/conversation-harness.test.cjs
```

`conversation-local-state` records all local keys/serialized bytes after three settled
note-save, four-source view choice, explicit Manager choice, generation and inert-Send
cycles on both actual shells. It preserves a fresh unsent phrase at each checkpoint and
rejects counterfeit zero counts/missing words. Eligibility is explicitly unclassified:
these raw baseline counts do not assert the later owners' zero-resolved-residue contract,
prune protected data or substitute for the separate uncertain-ACK/original fault schedules.

The Node tests test the fixture scheduler/transport/observer and action dispatch; they do
**not** stand in for the actual-presenter browser checks. The four older Node fixtures
(`claude-history-gap`, `claude-sessions`, `claude-live-sessions`, `opencode-conversations`)
still rewrite their old 200-row test window. Their migration belongs to U20/U29, not U01.

## Observation and evidence

Snapshots include real row/record/item identities, stable mounted-node IDs, exact raw words,
painted text, geometry, connection/flash state, native epoch, coverage/cursors, Following,
scroll, focus/caret, selected target, draft text, storage keys/bytes/writes, note state,
explicit marks and captured request/command/receipt facts. Desktop production accounting
is recorded separately from the observer's row-JSON accounting. Phone's absent production
byte accounting is **unavailable**, not zero. Invisible boundary rows may be retained in
desktop state or phone marks rather than mounted as prose; the observer never invents them.

The fixture Library is memory-only and SHA-names its invented saved bodies. Browser setter
interleavings over it do not prove production filesystem locking or saved-note version
durability. `test_conversation_baseline.py` separately drives ONE real pane Handler and
production item/session/saved-view stores over a disposable filesystem Library: both
clients read the base, A publishes with its HTTP reply held, B publishes and ACKs, then A's
reply arrives. All nine disjoint/overlap/delete schedules record exact words, replies and
durable-version observations. `KNOWN-FAILING` future no-loss properties remain failures
in that evidence; the test checks schedule/evidence, not a counterfeit green no-loss claim.
`test_conversation_fixtures.py` validates generated item keys and opaque refs through the
production `item_keys` parser, including backend/address/position fidelity.

## Isolated physical-device page

The existing fixture server can serve
`/transcription-pane/tests/conversation-device.html?source=host-stored&rows=531&items=3000`
on its own ephemeral origin, forwarded privately for the phone by the measurement owner.
Never use production 9911/9899. Nothing here changes the production Serve policy.
The actual `/m` markup runs at **top level**, not inside an iframe that substitutes a
keyboard viewport. All browser storage is replaced before any production script runs;
all API transport is memory-only. The exact provider URL used by Refine is intercepted
and converted to an inert fixture response, never sent to a provider.

The small **Fixture** disclosure opens an actual fixture note with the next Refine held,
releases that inert response, captures a snapshot and exports raw JSON. Use only invented
dictation. The ordinary app's Refine, glare, controls and note editor remain unchanged.
The export records actual head/control geometry, focus, note words/read-only state,
input events, row sets, coverage and storage/requests. Fixture source arrays are themselves
resident in the test page and are labelled as harness overhead, not hidden in production
accounting. It measures the current head, not a fake future canonical head.

Baseline probes are separate from regression assertions. A desired future property that
fails is evidence, not a green test or a permanent skip. Receipts contain fixture SHA-256s,
injected values, raw observations/times and environment/availability. No latency acceptance
threshold is chosen here. Real iPhone/WebKit memory, native keyboard/Wispr and physical
375/390-px normal/glare evidence remain unperformed without that device/engine; Chrome's
phone-width viewport is not relabelled device proof. See the U01 Result for exact receipts,
remaining measurement work and each of the six baseline dispositions.
