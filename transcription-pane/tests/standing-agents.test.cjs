// 🎛️ 📥 Standing agents (static/standing-agents.js): its pure helpers in a bare VM (no document, so nothing mounts), and the
// Programs page hooks (the section in the scroller, its stylesheet, its script before handle-links.js).
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
// conversation-selection.js: not executed here (source-text assertions only)

const STATIC = path.join(__dirname, '..', 'static');
const {inject, getMetadata} = require('./_app_metadata_fixture.cjs');
const ctx = {console, Intl, Date, Math, JSON, URLSearchParams, Number, String, Array, Map, Set, Object};
ctx.globalThis = ctx;
inject(ctx);   // the real server payload, as app-metadata.js provides it to the page
vm.runInNewContext(fs.readFileSync(path.join(STATIC, 'standing-agents.js'), 'utf8'), ctx, {filename: 'standing-agents.js'});
const SA = ctx.opcStandingAgents, P = SA.pure;
const NOW = Date.UTC(2026, 10, 19, 7, 40);  // 02:40 ET (EST)
const plain = v => JSON.parse(JSON.stringify(v));  // the VM's arrays and objects carry its own prototypes

test('nothing mounts without a document, and the API is frozen', () => {
  assert.equal(SA.instance, null);
  assert.ok(Object.isFrozen(SA) && Object.isFrozen(SA.pure));
  assert.deepEqual(plain(SA.AGENTS.map(a => [a.id, a.dock])),
    getMetadata().standing_agents.map(a => [a.id, a.dock]), 'all declared standing roles, including Desk, reach the browser');
  assert.deepEqual(plain(SA.agents()), plain(SA.AGENTS), 'agents() is the same live list the AGENTS getter reads');
});

test('the agents and their status words are the loaded App metadata\'s, read at call time', () => {
  const MD = getMetadata(), held = ctx.opcAppMetadata;
  try {
    assert.deepEqual(plain(SA.AGENTS.map(a => [a.id, a.icon, a.name, a.dock, a.dockName, a.status_words])),
      MD.standing_agents.map(a => [a.id, a.icon, a.name, a.dock, a.dockName, a.status_words]));
    ctx.opcAppMetadata = {get: () => ({standing_agents: [{id: 'allocator', icon: '🎛️', name: 'Allocator', dock: '[ap:5HJ140]',
      dockName: '🎛️ ALLOCATOR', history: 'the fixture', status_words: ['covering', 'stopped']}]})};
    assert.deepEqual(plain(SA.AGENTS.map(a => a.id)), ['allocator']);
    const waking = {ok: true, exit: 3, status: {...allocator.status, status: 'in_wake', reason: 'its wake is running'}};
    assert.equal(P.detailOf('allocator', waking, NOW).word, 'unknown', 'the words are the payload\'s own, never a browser list');
    ctx.opcAppMetadata = undefined;
    assert.throws(() => SA.agents(), {name: 'TypeError', message: /standing_agents/}, 'unavailable metadata fails loudly when used');
  } finally { ctx.opcAppMetadata = held; }
  assert.equal(P.detailOf('allocator', {ok: true, exit: 3, status: {...allocator.status, status: 'in_wake'}}, NOW).word, 'in_wake');
});

test('the CLI minute stamps parse as UTC; anything else is null', () => {
  assert.equal(P.parseUtc('2026-11-19 07:16 UTC'), Date.UTC(2026, 10, 19, 7, 16));
  for (const bad of [null, '', '2026-11-19 07:16', '2026-11-19T07:16Z', 1795590000]) assert.equal(P.parseUtc(bad), null);
});

test('Eastern 24-hour times, DST-correct, another day named; relative words', () => {
  assert.equal(P.et(Date.UTC(2026, 10, 19, 7, 16), NOW), '02:16');
  assert.equal(P.et(Date.UTC(2026, 10, 19, 4, 5), NOW), 'Nov 18 23:05');
  assert.equal(P.et(Date.UTC(2026, 6, 4, 16, 0), Date.UTC(2026, 6, 4, 18, 0)), '12:00');  // EDT, UTC-4
  assert.equal(P.et(undefined, NOW), '—');
  assert.equal(P.rel(NOW - 24 * 60000, NOW), '24 min ago');
  assert.equal(P.rel(NOW + 26 * 60000, NOW), 'in 26 min');
  assert.equal(P.rel(NOW + 30000, NOW), 'now');
  assert.equal(P.rel(NOW - 3 * 3600000, NOW), '3.0 h ago');
});

const allocator = {ok: true, exit: 0, readAt: NOW, status: {status: 'covering', session: 'cc-24c06f08-958c-4225-ae2b-9bc83632d943', page: '[ap:R7RI2Z]',
  title: 'Allocator-004', last_wake_at: '2026-11-19 07:16 UTC', next_wake_at: '2026-11-19 08:06 UTC', wakes: 4, host: 'alive (ready)',
  reason: 'last wake 2026-11-19 07:16 UTC; next 2026-11-19 08:06 UTC'}};
const inboxCovering = {ok: true, exit: 0, readAt: NOW, status: {status: 'covering', session: 'ses_inbox0001abcd', page: '[ap:P4IUX5]', title: 'Inbox-001',
  agent: 'quick-grok47sub-high', last_wake_at: '2026-11-19 07:31 UTC', next_wake_at: '2026-11-19 07:45 UTC', due_at: '2026-11-19 07:45 UTC',
  wakes: 9, host: 'alive (OpenCode)', reason: 'last wake …', open: 2, unhandled: 1, out: 'B0003'}};

test('each agent reads as its word, who, what it is doing and (not covering) the CLI\'s own reason', () => {
  const a = P.detailOf('allocator', allocator, NOW);
  assert.equal(a.word, 'covering'); assert.equal(a.who, 'Allocator-004'); assert.equal(a.reason, '');
  assert.equal(a.detail, 'last wake 02:16 (24 min ago) · next 03:06 (in 26 min) ET');
  assert.equal(a.page, '[ap:R7RI2Z]'); assert.equal(a.session, 'cc-24c06f08-958c-4225-ae2b-9bc83632d943');
  const i = P.detailOf('inbox', inboxCovering, NOW);
  assert.equal(i.detail, 'B0003 out with the primary · 2 held · batch due 02:45 (in 5 min) · 1 waiting for its disposition · last wake 02:31 (9 min ago) ET');
  const idle = P.detailOf('inbox', {...inboxCovering, status: {...inboxCovering.status, open: 0, unhandled: 0, out: null, due_at: null}}, NOW);
  assert.equal(idle.detail, 'nothing waiting · last wake 02:31 (9 min ago) ET');
  const stopped = P.detailOf('inbox', {ok: true, exit: 5, status: {status: 'stopped', session: null, reason: 'no inbox agent has registered'}}, NOW);
  assert.deepEqual([stopped.word, stopped.detail, stopped.reason, stopped.session], ['stopped', 'not running', 'no inbox agent has registered', null]);
  const overdue = P.detailOf('allocator', {ok: true, exit: 4, status: {...allocator.status, status: 'overdue', reason: 'its next wake (2026-11-19 06:06 UTC) was missed by 94 minutes'}}, NOW);
  assert.equal(overdue.reason, 'its next wake (2026-11-19 06:06 UTC) was missed by 94 minutes');
  const waking = P.detailOf('allocator', {ok: true, exit: 3, status: {...allocator.status, status: 'in_wake', reason: 'its wake is running'}}, NOW);
  assert.deepEqual([waking.word, waking.reason], ['in_wake', 'its wake is running'], 'in_wake is the server\'s own word list, so it is shown as it is');
  const broken = P.detailOf('allocator', {ok: false, error: 'oc.sh allocator_agent status --json gave no output (exit 2)'}, NOW);
  assert.deepEqual([broken.word, broken.reason, broken.session], ['unknown', 'oc.sh allocator_agent status --json gave no output (exit 2)', null]);
  assert.equal(P.detailOf('inbox', null, NOW).word, 'unknown');
});

const T = s => 1795590000 + s;  // epoch seconds, as log.jsonl writes them
const EVENTS = [
  {at: T(0), event: 'start', session: 'ses_inbox0001abcd', title: 'Inbox-001', agent: 'quick-grok47sub-high'},
  {at: T(60), event: 'in', n: 1, sender: 'Conductor -001 of [ap:ABC123]', program: '[ap:ABC123]', text: 'Received; nothing needed.'},
  {at: T(70), event: 'done', n: 1, note: 'acknowledgement'},
  {at: T(120), event: 'in', n: 2, sender: 'Conductor -002 of [ap:DEF456]', program: '[ap:DEF456]', text: 'May I merge U3?'},
  {at: T(130), event: 'held', n: 2, summary: 'asks to merge U3', recommends: 'merge'},
  {at: T(140), event: 'in', n: 3, sender: 'Seat allocator', text: 'spike: runaway'},
  {at: T(150), event: 'urgent', n: 3, summary: 'runaway spike'},
  {at: T(160), event: 'in', n: 4, sender: 'worker on [ap:GHI789]', program: '[ap:GHI789]', text: 'Where is the record?'},
  {at: T(170), event: 'replied', n: 4, to: '[ap:GHI789]', text: 'Under [ap:XYZ123].', rc: 0},
  {at: T(900), event: 'batched', batch: 'B0001', items: [2, 3], urgent: false, to: 'Manager-Session-306', text: '📦 Batch B0001 · 2 items'},
  {at: T(1500), event: 'answered', batch: 'B0001', lines: 2, ignored: [], text: 'B0001.1 → [ap:DEF456]: Yes, merge.\nB0001.2 (noted)'},
  {at: T(1501), event: 'relayed', batch: 'B0001', item: 2, target: '[ap:DEF456]', kind: 'writes', under: null, text: 'Yes, merge.', rc: 0},
  {at: T(1502), event: 'noted', batch: 'B0001', n: 3},
  {at: T(1600), event: 'in', n: 5, sender: 'Conductor -001 of [ap:ABC123]', program: '[ap:ABC123]', text: 'HALT: which way?'},
  {at: T(1610), event: 'held', n: 5, summary: 'HALT: asks which way'},
  {at: T(2500), event: 'batched', batch: 'B0002', items: [5], to: 'Manager-Session-306', text: '📦 Batch B0002 · 1 item'},
  {at: T(3000), event: 'answered', batch: 'B0002', lines: 1, text: 'B0002.1 → [ap:ABC123] (rules, under [ap:QQQQQQ]): Left.'},
  {at: T(3001), event: 'relayed', batch: 'B0002', item: 5, target: '[ap:ABC123]', kind: 'rules', under: '[ap:QQQQQQ]', text: 'Left.', rc: 1},
  {at: T(3100), event: 'asked-again', batch: 'B0002', rc: 0},
];

test('the log reads as item threads (newest first) with each item\'s fate, and as batches with their reply and relays', () => {
  const {items, batches, life} = P.threads(EVENTS);
  assert.deepEqual(plain(items.map(i => [i.n, i.state])), [[5, 'relay-failed'], [4, 'answered'], [3, 'noted'], [2, 'relayed'], [1, 'settled']]);
  const two = items.find(i => i.n === 2);
  assert.equal(two.in.text, 'May I merge U3?');
  assert.deepEqual(plain(two.steps.map(s => s.kind)), ['held', 'batched', 'answered', 'relayed']);
  assert.deepEqual(plain(items.find(i => i.n === 3).steps.map(s => s.kind)), ['urgent', 'batched', 'answered', 'noted']);
  assert.deepEqual(plain(items.find(i => i.n === 5).steps.map(s => s.kind)), ['held', 'batched', 'answered', 'relayed', 'asked-again']);
  assert.deepEqual(plain(batches.map(b => [b.id, b.items.join(','), b.answers.length, b.relays.length, b.notes.length, b.warnings.length])),
    [['B0002', '5', 1, 1, 0, 1], ['B0001', '2,3', 1, 1, 1, 0]]);
  assert.deepEqual(plain(life.map(e => e.event)), ['start']);
  // An item whose arrival is outside the window keeps its later steps and dates by its first one.
  const late = P.threads([{at: T(10), event: 'held', n: 9, summary: 'x'}]).items[0];
  assert.equal(late.in, null); assert.equal(late.at, T(10) * 1000); assert.equal(late.state, 'held');
  assert.deepEqual(plain(P.threads(null)), {items: [], batches: [], life: []});
});

test('the window\'s tally names what came in and what became of it', () => {
  assert.equal(P.counts(EVENTS), '5 in · 1 settled by the inbox · 1 answered by the inbox · 2 held · 1 urgent · 2 batches · 2 answered by the primary · 2 relayed · 1 relays failed · 1 noted');
  assert.equal(P.counts([]), 'nothing in this window');
});

test('each step says who acted: bookkeeping by the inbox, decisions as the primary\'s own words', () => {
  assert.match(P.stepLine('done', {note: 'ack'})[1], /settled by the inbox, nothing sent \(bookkeeping\)/);
  assert.match(P.stepLine('replied', {to: '[ap:GHI789]', rc: 0})[1], /^answered by the inbox → \[ap:GHI789\]$/);
  assert.match(P.stepLine('relayed', {target: '[ap:ABC123]', kind: 'rules', under: '[ap:QQQQQQ]', rc: 0})[1], /the primary's words, verbatim$/);
  assert.match(P.stepLine('relayed', {target: '[ap:ABC123]', kind: 'writes', rc: 1})[1], /FAILED \(exit 1\)$/);
  assert.match(P.stepLine('unanswered', {batch: 'B0002'})[1], /nothing guessed/);
});

test('both Programs pages carry the hook: the section above the Programs host, its stylesheet, its script before handle-links.js', () => {
  for (const page of ['sessions.html']) {
    const html = fs.readFileSync(path.join(STATIC, page), 'utf8');
    assert.equal(html.match(/<section id="standing-agents"/g)?.length, 1, page);
    const asideStart = html.indexOf('<aside');
    const hostStart = html.indexOf('<div id="v2-programs-host"');
    assert.ok(asideStart >= 0 && hostStart > asideStart, page);
    const sidebar = html.slice(asideStart, hostStart);
    assert.ok(sidebar.includes('<section id="standing-agents" class="standing-agents" aria-label="Standing agents"></section>'), page);
    assert.ok(sidebar.includes('<link rel="stylesheet" href="/standing-agents.css">'), page);
    const scripts = [...html.matchAll(/<script src="([^"]+)"/g)].map(m => m[1]);
    assert.equal(scripts.filter(s => s === '/standing-agents.js').length, 1, page);
    assert.ok(scripts.indexOf('/standing-agents.js') > scripts.indexOf('/sessions.js'), page);
    assert.equal(scripts.at(-1), '/handle-links.js', page);
  }
});
