// The Running list's token gauges (static/running-gauges.js): its DOM-free half directly, then the production strip
// (static/running-strip.js) with the gauges mounted, in a small DOM double. The answers are pane_tokens' own for its
// synthetic ledger (fixtures/tokens/gauges.json, proven by test_pane_tokens.py). No server, no ledger, no network.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const C = require('../static/tokens-core.js'), G = require('../static/running-gauges.js');
const {inject, getMetadata} = require('./_app_metadata_fixture.cjs');
inject();   // the real server payload, as app-metadata.js provides it to the page
const A = require('./fixtures/tokens/gauges.json');
const F = require('./fixtures/tokens/gauges-finished.json');
const strip = fs.readFileSync(path.join(__dirname, '../static/running-strip.js'), 'utf8');
const html = fs.readFileSync(path.join(__dirname, '../static/index.html'), 'utf8');
const DAY = A['24h'], T0 = 1800000000, H = 3600, EDGE = DAY.asOf;
const FULL = '[ap:FULLAA]', QUICK = '[ap:QUICKA]';
const item = (key, kind, name, ledger, extra = {}) => ({key, kind, name, title: name, handle: null, busy: 1, waiting: 0, lines: [], sessions: [], opens: 'it', ledger, started: T0 - 6 * H, ...extra});
const ITEMS = [item('p:FULLAA', 'full', 'Full one', {program: FULL}), item('p:QUICKA', 'quick', 'Quick one', {program: QUICK}),
  item('s:ses_inbox19', 'quick-worker', 'Inbox-019', {sessions: ['ses_inbox19', 'ses_helpjob']}), item('s:job', 'quick-worker', 'A small job', {sessions: ['job']}),
  item('s:cc-fork1', 'forklift', '🚜 the quick fixture', {sessions: ['cc-fork1']})];
const names = answer => answer.gauges.roles.map(role => role.key);
const sum = list => list.reduce((a, b) => a + b, 0);

test('the bucket is automatic: the widest of the route\'s buckets that still gives at least twelve bars, and the request is a window, a bucket and gauges', () => {
  assert.deepEqual(G.RANGES.map(r => [r[0], r[1], G.gaugeBucket(r[2]), r[2] / G.gaugeBucket(r[2])]),
    [['1h', '1 h', 300, 12], ['6h', '6 h', 900, 24], ['24h', '24 h', 3600, 24], ['7d', '7 d', 21600, 28], ['30d', '30 d', 86400, 30]]);
  assert.ok(G.RANGES.every(r => C.BUCKETS.includes(G.gaugeBucket(r[2]))), 'only buckets the route takes');
  assert.deepEqual(G.gaugeRequest('24h'), {schemaVersion: 1, last: 86400, bucket: 3600, gauges: true});
  assert.deepEqual(G.gaugeRequest('nonsense'), G.gaugeRequest('24h'), 'an unknown range is the day');
  assert.deepEqual(Object.keys(A).sort(), ['1h', '24h', '24h-next', '30d', '6h', '7d']);
  for (const [id, , seconds] of G.RANGES) assert.deepEqual([A[id].window.last, A[id].bucket.seconds], [seconds, G.gaugeBucket(seconds)], id);
});

test('a row is matched to its ledger key: a program by its handle, a freestanding tree by its sessions, a standing agent by its lane', () => {
  const full = G.matchEntry(ITEMS[0], DAY);
  assert.deepEqual([full.state, full.how, full.key, full.tokens, full.usageUnknown], ['data', 'program', FULL, DAY.gauges.programs[FULL].tokens, 1]);
  assert.equal(full.cells, DAY.gauges.programs[FULL].cells);
  const job = G.matchEntry(ITEMS[3], DAY);
  assert.deepEqual([job.state, job.how, job.tokens, job.label], ['data', 'sessions', DAY.gauges.sessions.job.tokens, 'its session']);
  assert.deepEqual(job.cells, DAY.gauges.sessions.job.cells.map(cell => [cell[0], DAY.gauges.sessions.job.role, cell[1]]));
  const fork = G.matchEntry(ITEMS[4], DAY);     // a forklift's own sessions, though the ledger counts them in the program it launched
  assert.deepEqual([fork.state, fork.how, fork.tokens], ['data', 'sessions', DAY.gauges.sessions['cc-fork1'].tokens]);
  assert.equal(names(DAY)[fork.cells[0][1]], 'fork / forklift');
  const inbox = G.matchEntry(ITEMS[2], DAY), lane = DAY.gauges.programs['lane:inbox'], helper = DAY.gauges.sessions.ses_helpjob;
  assert.deepEqual([inbox.state, inbox.how, inbox.key, inbox.label], ['data', 'standing', 'lane:inbox', 'Inbox agent']);
  assert.equal(inbox.tokens, lane.tokens + helper.tokens, 'the whole lane (every Inbox session in the range) and what else its own tree holds');
  assert.equal(inbox.own, DAY.gauges.sessions.ses_inbox19.tokens + helper.tokens);
  assert.ok(lane.tokens > DAY.gauges.sessions.ses_inbox19.tokens, 'an earlier Inbox session is in the lane too');
  const two = G.matchEntry(item('s:job', 'quick-worker', 'A job and its helper', {sessions: ['job', 'ses_helpjob', 'never-seen']}), DAY);
  assert.deepEqual([two.how, two.label, two.tokens], ['sessions', 'its 3 sessions', DAY.gauges.sessions.job.tokens + helper.tokens]);
  assert.equal(sum(two.cells.map(cell => cell[2])), two.tokens);
  const newInbox = G.matchEntry(item('s:ses_new', 'quick-worker', 'Inbox-020', {sessions: ['ses_new']}, {started: EDGE + 60}), DAY);
  assert.deepEqual([newInbox.state, newInbox.how, newInbox.why], ['unmatched', 'sessions', 'not-yet'], 'a session the ledger has not seen is not guessed into a lane from its title; the payload names the standing lanes');
  const alloc = G.matchEntry(item('s:cc-alloc13', 'quick-worker', 'Allocator-013', {sessions: ['cc-alloc13']}), A['1h']);
  assert.deepEqual([alloc.state, alloc.how, alloc.key, alloc.last], ['empty', 'standing', 'lane:allocator', A['1h'].gauges.known.programs['lane:allocator']]);
});

test('the standing lane is the answer\'s own g.standing key of the lead session: no title pattern guesses one', () => {
  const source = fs.readFileSync(path.join(__dirname, '../static/running-gauges.js'), 'utf8');
  assert.ok(!/STANDING_NAME/.test(source) && !/(Allocator|Inbox)-\d/.test(source), 'the retired title regex is gone from the file');
  const plain = G.matchEntry(item('s:tap', 'quick-worker', 'Inbox-020', {sessions: ['tap']}), DAY);
  assert.equal(plain.how, 'sessions', 'a title that merely looks like a standing agent is not one: the payload names the lanes');
  assert.equal(plain.state, 'data');
});

test('no tokens in the range is an empty gauge; what the ledger does not hold is unmatched, and says why', () => {
  const old = G.matchEntry(item('p:OLDPRG', 'full', 'Old one', {program: '[ap:OLDPRG]'}), DAY);
  assert.deepEqual([old.state, old.why, old.tokens, old.last, old.cells], ['empty', null, 0, DAY.gauges.known.programs['[ap:OLDPRG]'], []]);
  const quiet = G.matchEntry(item('s:cc-quiet', 'quick-worker', 'Quiet', {sessions: ['cc-quiet']}), DAY);
  assert.deepEqual([quiet.state, quiet.last], ['empty', DAY.gauges.known.sessions['cc-quiet'][0]]);
  const fresh = G.matchEntry(item('s:cc-new', 'quick-worker', 'Just started', {sessions: ['cc-new']}, {started: EDGE + 60}), DAY);
  assert.deepEqual([fresh.state, fresh.why], ['unmatched', 'not-yet']);
  const program = G.matchEntry(item('p:NEWPRG', 'quick', 'New program', {program: '[ap:NEWPRG]'}, {started: EDGE + 1}), DAY);
  assert.deepEqual([program.state, program.why, program.how], ['unmatched', 'not-yet', 'program']);
  const stranger = G.matchEntry(item('s:cc-none', 'quick-worker', 'Stranger', {sessions: ['cc-none']}), DAY);
  assert.deepEqual([stranger.state, stranger.why, stranger.tokens], ['unmatched', 'not-held', 0]);
  for (const ledger of [undefined, {}, {sessions: []}, {sessions: [null, '']}, {program: ''}])
    assert.deepEqual([G.matchEntry({key: 'r:x', name: 'x', ledger}, DAY).state, G.matchEntry({key: 'r:x', name: 'x', ledger}, DAY).why], ['unmatched', 'no-key']);
  const now = EDGE + 300, words = (it, match) => G.gaugeWords(it, match, null, DAY, 0, now).lines.map(line => line[1]).join(' | ');
  assert.match(words(ITEMS[0], old), /No tokens in this range: an empty gauge\. Its newest round trip in the ledger: Jan 1[23] /);
  assert.match(words({name: 'Just started', started: EDGE + 60}, fresh), /Not in the ledger yet: it started .* after the ledger’s edge .*The next build is due ≈ /);
  assert.match(words({name: 'Stranger'}, stranger), /Not matched: the ledger holds no round trip of its session in the last 3 days\. Nothing is drawn\./);
  assert.match(words({name: 'P'}, {...program, why: 'not-held'}), /no round trip under \[ap:NEWPRG\] in the last 7 days/);
  assert.match(words({name: 'x'}, G.matchEntry({key: 'r:x', name: 'x'}, DAY)), /carries no program handle or session id/);
  assert.deepEqual([old, quiet, fresh, stranger].map(match => G.summaryWords(match, DAY)), ['Tokens, last 24 h, a bar per 1 h: none in this range',
    'Tokens, last 24 h, a bar per 1 h: none in this range', 'Tokens, last 24 h, a bar per 1 h: not in the ledger yet', 'Tokens, last 24 h, a bar per 1 h: not matched in the ledger']);
});

test('one scale for every gauge: a full-height bar is the largest bucket of any entry, a tenth of the tokens is a tenth of the height, and nothing is drawn where there are no tokens', () => {
  const matches = ITEMS.map(it => G.matchEntry(it, DAY)), bars = matches.map(match => G.gaugeBars(match, DAY)), scale = G.sharedScale(bars);
  assert.equal(scale, Math.max(...bars.map(b => b.max))); assert.equal(scale, bars[0].max, 'the full program holds the largest bar');
  for (const [n, b] of bars.entries()) {
    assert.equal(b.count, 24); assert.equal(sum(b.totals), matches[n].tokens); assert.equal(b.total, matches[n].tokens);
    assert.equal(sum(b.roles.map(role => role.tokens)), b.total);
    for (let i = 0; i < b.count; i++) {
      const pixels = G.barPixels(b.stacks[i], scale, 140), height = sum(pixels.map(part => part[1]));
      if (!b.totals[i]) assert.deepEqual(pixels, [], 'no tokens, no bar');
      else { assert.equal(height, Math.max(1, Math.round(b.totals[i] / scale * 140))); assert.ok(pixels.every(part => part[1] > 0)); }
    }
  }
  assert.equal(sum(G.barPixels(bars[0].stacks[bars[0].peak], scale, 14).map(part => part[1])), 14, 'the largest bar is the full height');
  assert.deepEqual(G.barPixels([[0, 10]], 100, 140), [[0, 14]], 'a tenth of the tokens, a tenth of the height');
  assert.deepEqual(G.barPixels([[0, 6], [1, 3], [2, 1]], 10, 10), [[0, 6], [1, 3], [2, 1]], 'a stack keeps its shares');
  assert.deepEqual(G.barPixels([[0, 1]], 1e6, 14), [[0, 1]], 'tokens are never drawn as nothing');
  assert.deepEqual(G.barPixels([[0, 50], [1, 50]], 1e6, 14), [[0, 1]], 'one pixel goes to one role');
  assert.deepEqual([G.barPixels([], 100, 14), G.barPixels([[0, 0]], 100, 14), G.barPixels([[0, 5]], 0, 14)], [[], [], []]);
  assert.equal(G.sharedScale([null, undefined]), 0);
  const stack = bars[0].stacks[bars[0].peak].map(part => names(DAY)[part[0]]);
  assert.deepEqual(stack, stack.slice().sort((a, b) => Object.keys(G.ROLE_COLORS).indexOf(a) - Object.keys(G.ROLE_COLORS).indexOf(b)), 'a stack is in the key\'s order, bottom first');
  assert.deepEqual([G.barPitch(12), G.barPitch(13), G.barPitch(24), G.barPitch(25), G.barPitch(31)], [4, 4, 2, 2, 2]);
});

test('one colour for every seat role: the server\'s own table, the pane\'s own colour for what is unknown, and a colour of its own for a role named later', () => {
  const MD = getMetadata(), table = MD.stamp_rows.role_colors, colors = [...new Set(Object.values(G.ROLE_COLORS))];
  assert.deepEqual(G.ROLE_COLORS, table, 'the whole table is the App metadata payload itself, read at call time, never a second copy');
  // A Conductor fork sits right after Conductor in a shade of its own; every other leading role keeps its palette colour.
  const pinned = colors.filter(color => color !== table['Conductor fork']);
  assert.deepEqual(pinned.slice(0, 12), C.PALETTE, 'the twelve leading roles carry the Tokens pane\'s palette, in its order');
  assert.deepEqual(Object.keys(G.ROLE_COLORS).slice(0, 5), ['Conductor', 'conductor', 'Conductor fork', 'conductor_fork', 'quick worker'],
    'both spellings the server keeps for every live colour, in its own order');
  for (const role of ['Conductor', 'implementer', 'helper', 'quick worker', 'fork / forklift', 'allocator', 'inbox agent', 'RECON', 'test analyst', 'prompt author', 'findings auditor'])
    assert.equal(G.roleColor({key: role, tag: 'value'}), table[role]);
  assert.equal(G.roleColor('implementer'), table.implementer, 'a plain string role (a legacy caller) resolves the same colour');
  assert.equal(G.roleColor('conductor_fork'), table['Conductor fork'], 'a canonical seat-role id resolves its label\'s colour');
  assert.equal(G.roleColor({key: 'unknown', tag: 'missing'}), C.TAG_COLORS.missing); assert.equal(G.roleName({key: 'unknown', tag: 'missing'}), 'role unknown');
  const later = G.roleColor({key: 'a role named next year', tag: 'value'});
  assert.match(later, /^#[0-9a-f]{6}$/); assert.equal(later, G.roleColor({key: 'a role named next year', tag: 'value'})); assert.ok(!colors.includes(later));
  for (const answer of Object.values(A)) for (const role of answer.gauges.roles) assert.ok(role.tag === 'missing' || table[role.key], role.key + ' has a colour of its own');
});

test('the colour table is the loaded App metadata on every call, never captured at load', () => {
  const held = globalThis.opcAppMetadata, fake = {Conductor: '#010203', conductor: '#010203'};
  try {
    globalThis.opcAppMetadata = {get: () => ({stamp_rows: {role_colors: fake}})};
    assert.deepEqual(G.ROLE_COLORS, fake);
    assert.equal(G.roleColor({key: 'Conductor', tag: 'value'}), '#010203');
    const spare = G.roleColor({key: 'implementer', tag: 'value'});
    assert.match(spare, /^#[0-9a-f]{6}$/);
    assert.equal(spare, G.roleColor('implementer'), 'a role the payload does not name keeps its deterministic spare colour');
    globalThis.opcAppMetadata = undefined;
    assert.throws(() => G.roleColor({key: 'Conductor', tag: 'value'}), TypeError, 'unavailable metadata fails loudly when used');
  } finally { globalThis.opcAppMetadata = held; }
  assert.deepEqual(G.ROLE_COLORS, getMetadata().stamp_rows.role_colors);
});

test('a Conductor fork\'s tokens sit right beside the Conductor\'s, in the key and in every bar\'s stack', () => {
  const keys = Object.keys(G.ROLE_COLORS);
  assert.deepEqual(keys.slice(keys.indexOf('Conductor'), keys.indexOf('Conductor fork') + 1), ['Conductor', 'conductor', 'Conductor fork'],
    'nothing but the Conductor\'s own canonical id sits between it and its fork');
  assert.equal(G.roleColor({key: 'Conductor fork', tag: 'value'}), G.ROLE_COLORS['Conductor fork']);
  // The fixture's day, with its implementer slice taken as Conductor forks: in each bar both are in, the fork's part is
  // stacked directly on the Conductor's, ahead of every other role.
  const day = JSON.parse(JSON.stringify(DAY)), fork = day.gauges.roles.findIndex(role => role.key === 'implementer');
  const base = day.gauges.roles.findIndex(role => role.key === 'Conductor');
  Object.assign(day.gauges.roles[fork], {key: 'Conductor fork', label: 'Conductor fork'});
  const bars = G.gaugeBars(G.matchEntry(ITEMS[0], day), day);
  const both = bars.stacks.filter(stack => stack.some(part => part[0] === fork) && stack.some(part => part[0] === base));
  assert.ok(both.length > 0, 'the fixture has bars with both slices');
  for (const stack of both) {
    const order = stack.map(part => part[0]);
    assert.equal(order.indexOf(fork), order.indexOf(base) + 1, 'the fork\'s slice is next to the Conductor\'s');
  }
});

test('a gauge\'s hover gives the entry, the range, the largest bucket and the total by seat role', () => {
  const match = G.matchEntry(ITEMS[0], DAY), bars = G.gaugeBars(match, DAY), words = G.gaugeWords(ITEMS[0], match, bars, DAY, bars.max, EDGE + 300);
  const text = words.lines.map(line => line[1]);
  assert.equal(text[0], 'Full one');
  assert.equal(text[1], 'Tokens · last 24 h, a bar per 1 h · ledger through ' + C.fmtClock(EDGE) + ' (5 min old)');
  assert.equal(text[2], 'Total 1.8 M tokens (1,761,920, cache reads included) · ' + FULL);
  assert.equal(text[3], 'Largest bar: ' + C.fmtTokens(bars.max) + ' in the 1 h from ' + C.fmtClock(DAY.bucket.t0 + bars.peak * 3600));
  assert.match(text[4], /^1 round trip of unknown usage/);
  assert.equal(text.at(-1), 'One scale for every gauge: a full-height bar is ' + C.fmtTokens(bars.max) + ' in 1 h.');
  assert.deepEqual(words.roles.map(role => role.label), ['Conductor', 'implementer', 'helper', 'RECON', 'test analyst']);
  assert.equal(sum(words.roles.map(role => role.tokens)), match.tokens);
  assert.ok(words.roles.every(role => /^#[0-9a-f]{6}$/.test(role.color) && /%$/.test(role.share)));
  // beside each role, its tokens by the model that spent them; the entry's models, the largest first, are the card's key
  assert.ok(words.roles.every(role => role.models.length > 0 && sum(role.models.map(m => m.tokens)) === role.tokens && role.models.every(m => /^#[0-9a-f]{6}$/.test(m.color))));
  assert.equal(sum(words.models.map(m => m.tokens)), match.tokens);
  assert.deepEqual(words.models.map(m => m.tokens), words.models.map(m => m.tokens).sort((a, b) => b - a));
  assert.ok(words.models.some(m => m.label === 'claude-opus-5-5'));
  const bare = structuredClone(DAY); delete bare.gauges.models; for (const p of Object.values(bare.gauges.programs)) delete p.models;   // a server from before models
  const plain = G.matchEntry(ITEMS[0], bare), plainWords = G.gaugeWords(ITEMS[0], plain, G.gaugeBars(plain, bare), bare, bars.max, EDGE);
  assert.ok(plainWords.roles.every(role => role.models.length === 0) && plainWords.models.length === 0);
  const inboxBars = G.gaugeBars(G.matchEntry(ITEMS[2], DAY), DAY);   // a standing agent's lane with its own tree: the models merge as the cells do
  assert.ok(inboxBars.roles.length > 0 && inboxBars.roles.every(role => sum(role.models.map(m => m.tokens)) === role.tokens));
  const inbox = G.matchEntry(ITEMS[2], DAY), said = G.gaugeWords(ITEMS[2], inbox, G.gaugeBars(inbox, DAY), DAY, bars.max, EDGE).lines[2][1];
  assert.match(said, /· Inbox agent: every session of it in the range \(this one’s own: /);
  assert.equal(G.scaleWords(bars.max, DAY), 'full bar = ' + C.fmtTokens(bars.max) + ' / 1 h'); assert.equal(G.scaleWords(0, DAY), 'no tokens in range');
});

// ---------------------------------------------------------------- the strip with its gauges, in a DOM double
class Node {
  constructor(tag = 'div', doc = null) { this.tag = tag; this.doc = doc; this.children = []; this.parentNode = null; this.dataset = {}; this.attributes = {}; this.style = {}; this.hidden = false; this.content = ''; this.className = ''; this.value = ''; }
  get ownerDocument() { return this.doc; }
  get textContent() { return this.content + this.children.map(c => c.textContent).join(''); }
  set textContent(v) { this.content = String(v); for (const c of this.children) c.parentNode = null; this.children = []; }
  get firstChild() { return this.children[0] || null; }
  get lastChild() { return this.children.at(-1) || null; }
  get isConnected() { let n = this; while (n.parentNode) n = n.parentNode; return n === this.doc?.root; }
  get offsetWidth() { return 300; }
  get offsetHeight() { return 80; }
  append(...nodes) { for (const n of nodes) { n.remove(); n.parentNode = this; this.children.push(n); } }
  insertBefore(node, before) { node.remove(); node.parentNode = this; this.children.splice(this.children.indexOf(before), 0, node); }
  replaceChildren(...nodes) { for (const c of this.children) c.parentNode = null; this.children = []; this.append(...nodes); }
  remove() { if (this.parentNode) { const p = this.parentNode; p.children.splice(p.children.indexOf(this), 1); this.parentNode = null; } }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  getAttribute(k) { return this.attributes[k] ?? null; }
  addEventListener() {}
  querySelector(sel) { const cls = sel.slice(1); const walk = n => { if (String(n.className).split(' ').includes(cls)) return n; for (const c of n.children) { const hit = walk(c); if (hit) return hit; } return null; }; return walk(this); }
  getBoundingClientRect() { return {left: 10, top: 40, bottom: 56}; }
}
const flush = async () => { for (let i = 0; i < 12; i++) await new Promise(resolve => setImmediate(resolve)); };
const RANGE_OF = {3600: '1h', 21600: '6h', 86400: '24h', 604800: '7d', 2592000: '30d'};
function fixture({items = ITEMS, recent = [], stored = {}, now = EDGE + 240, withKey = true, held = false, heldFixed = false, oldFixed = false} = {}) {
  const doc = {hidden: false, body: {classList: {contains: c => c === 'claude-mode'}}, defaultView: {innerWidth: 1200, innerHeight: 800, addEventListener() {}}, addEventListener() {}};
  doc.createElement = tag => new Node(tag, doc);
  doc.createTextNode = text => { const node = new Node('#text', doc); node.textContent = text; return node; };
  const root = new Node('body', doc); doc.root = root;
  const box = new Node('section', doc); box.id = 'running-strip'; box.hidden = true; root.append(box);
  const head = new Node('div', doc); head.className = 'rs-head';
  const toggle = new Node('button', doc); toggle.className = 'rs-toggle'; const summary = new Node('span', doc); summary.className = 'rs-summary dim'; head.append(toggle, summary);
  const key = new Node('div', doc); key.className = 'rs-key'; key.hidden = true;
  const list = new Node('div', doc); list.className = 'rs-list';
  const card = new Node('div', doc); card.className = 'rs-card'; card.hidden = true;
  box.append(head, ...(withKey ? [key] : []), list, card);
  doc.getElementById = id => (id === 'running-strip' ? box : null);
  const h = {doc, box, list, card, toggle, now, asked: [], next: false, fail: false, old: false, oldFixed, held: held ? [] : null, heldFixed: heldFixed ? [] : null, recent,
    snapshot: {schemaVersion: 1, source: 'live', items}, opens: [], timers: new Map(), id: 0};
  h.transport = async body => {
    h.asked.push(body);
    if (h.held) await new Promise(resolve => h.held.push(resolve));
    if (body.from !== undefined && h.heldFixed) await new Promise(resolve => h.heldFixed.push(resolve));
    if (h.fail) return {status: 502, data: {schemaVersion: 1, status: 'error', error: 'cannot read the usage ledger: database is locked'}};
    if (h.old && body.gauges) return {status: 400, data: {schemaVersion: 1, status: 'error', error: 'Tokens does not take gauges'}};
    if (h.oldFixed && body.from !== undefined) return {status: 400, data: {schemaVersion: 1, status: 'error', error: 'historical gauges are not supported'}};
    const day = h.next ? A['24h-next'] : DAY;
    const fixed = body.from === undefined ? null : Object.values(F).find(row => row.end === body.to)?.answers[RANGE_OF[body.to - body.from]];
    const data = body.gauges ? (fixed || (body.last === 86400 ? day : A[RANGE_OF[body.last]])) : {schemaVersion: 1, status: 'ok', asOf: day.asOf, builtAt: day.builtAt, series: []};
    return {status: 200, data: {...data, ...(fixed ? {asOf: day.asOf} : {}), servedAt: h.now * 1000, cacheHit: false}};
  };
  const storage = {data: new Map(Object.entries(stored)), getItem(k) { return this.data.get(k) ?? null; }, setItem(k, v) { this.data.set(k, v); }};
  h.storage = storage;
  h.gauges = G.mount(box, {list, storage, transport: h.transport, clock: () => h.now});
  const timers = {setTimeout: (f, ms) => { h.timers.set(++h.id, f); return h.id; }, clearTimeout: id => h.timers.delete(id), setInterval: () => 0, clearInterval() {}};
  const ctx = {JSON, Date: class extends Date { static now() { return h.now * 1000; } }, Math, Object, String, Number, Map, Array}; ctx.globalThis = ctx;
  inject(ctx);            // the strip reads the page's one App metadata payload, as app-metadata.js provides it
  vm.runInNewContext(strip, ctx);
  h.strip = ctx.opcRunningStrip.mount(doc, {frame: () => ({contentWindow: {opcSidebar: {running: () => h.snapshot, recent: () => ({schemaVersion: 1, source: 'live', items: h.recent}), openRunning: k => { h.opens.push(k); return {key: k}; }}}}), storage, timers, revealPane() {}, gauges: h.gauges, clock: () => h.now * 1000});
  h.key = box.querySelector('.rs-key');
  h.gaugeRequests = () => h.asked.filter(body => body.gauges); h.checks = () => h.asked.filter(body => !body.gauges);
  h.tick = async (seconds = 1) => { h.now += seconds; h.strip.tick(); await flush(); };
  h.fire = () => { for (const [id, f] of [...h.timers]) { h.timers.delete(id); f(); } };
  return h;
}

test('index.html loads the gauges before the strip and carries their key over the list', () => {
  const core = html.indexOf('<script src="tokens-core.js"></script>'), gauges = html.indexOf('<script src="running-gauges.js"></script>'), last = html.indexOf('<script src="running-strip.js"></script>');
  assert.ok(core > 0 && core < gauges && gauges < last, 'tokens-core.js, running-gauges.js, then running-strip.js');
  const section = html.slice(html.indexOf('<section id="running-strip"'), html.indexOf('<section id="target-row"'));
  assert.ok(section.indexOf('class="rs-head"') < section.indexOf('class="rs-key"') && section.indexOf('class="rs-key"') < section.indexOf('class="rs-list"'), 'the key sits under the header, over the list');
  assert.match(section, /<div class="rs-key"[^>]* hidden><\/div>/);
});

const FINISHED = Object.entries(F).map(([kind, f]) => item('p:' + f.program.slice(4, -1), kind, 'Finished ' + kind, {program: f.program}, {endedAt: f.end, busy: 0}));
const fixedRequests = h => h.asked.filter(body => body.from !== undefined);
const finishedRows = h => h.list.querySelector('.rs-recent-list')?.children || [];
// An rs-line is a group whose content cells (the gauge first, the span last) live inside its one entry button.
const gaugeOf = row => row.querySelector('.rs-gauge');

test('finished gauges use the same selected duration and bucket ending at each program’s own last activity, without changing the running request or scale', async () => {
  const h = fixture({items: ITEMS.slice(2), recent: FINISHED}); await flush();
  assert.deepEqual(h.asked[0], G.gaugeRequest('24h'), 'the existing shared running request is untouched');
  assert.deepEqual(fixedRequests(h), FINISHED.map(it => G.finishedRequest('24h', it.endedAt)));
  const runningScale = G.sharedScale(ITEMS.slice(2).map(it => G.gaugeBars(G.matchEntry(it, DAY), DAY)));
  assert.equal(h.gauges.state.scale, runningScale, 'finished bars never change the running scale');
  const rows = finishedRows(h);
  assert.equal(rows.length, 2);
  for (const row of rows) {
    const model = h.gauges.model(row.dataset.key), a = model.answer;
    assert.equal(gaugeOf(row).tag, 'canvas'); assert.equal(gaugeOf(row).style.height, '14px');
    assert.deepEqual([a.window.from, a.window.to], [model.item.endedAt - 86400, model.item.endedAt]);
    assert.equal(a.bucket.seconds, DAY.bucket.seconds); assert.equal(model.bars.count, DAY.bucket.count);
    assert.equal(model.match.tokens, a.gauges.programs[model.item.ledger.program].tokens);
    assert.equal(gaugeOf(row).dataset.state, 'data');
    assert.match(gaugeOf(row).getAttribute('aria-label'), /last 24 h ending .*a bar per 1 h/);
    assert.equal(model.scale, h.gauges.state.finished.scale);
  }
  assert.equal(h.gauges.state.finished.scale, Math.max(...rows.map(row => h.gauges.model(row.dataset.key).bars.max)));
  const row = rows[0]; row.querySelector('.rs-span').onpointerenter(); gaugeOf(row).onpointerenter();
  assert.match(h.card.textContent, /last 24 h ending /);
  assert.ok(h.card.children.some(n => n.className === 'rs-card-roles'), 'the same per-model bars by seat role');
  assert.match(h.card.textContent, /One scale for recently finished gauges, separate from running/);
  gaugeOf(row).onpointerleave(); assert.match(h.card.textContent, /not running · last active/);
  row.onclick(); assert.deepEqual(h.opens, [row.dataset.key]);
  await h.tick(65);
  assert.equal(fixedRequests(h).length, 2, 'the same ledger build does not reread fixed windows');
  h.next = true; await h.tick(65);
  assert.equal(fixedRequests(h).length, 4, 'a new build rereads both ends without moving either window');
  assert.deepEqual(fixedRequests(h).slice(2), fixedRequests(h).slice(0, 2));
});

test('finished-only lists keep the range key; changing it rereads their fixed windows, folding the section reads none, and equal ends share one answer', async () => {
  const h = fixture({items: [], recent: FINISHED}); await flush();
  assert.equal(h.key.hidden, false, 'the range remains available with nothing running');
  const before = fixedRequests(h).length;
  h.gauges.select.value = '1h'; h.gauges.select.onchange(); await flush();
  assert.deepEqual(fixedRequests(h).slice(before), FINISHED.map(it => G.finishedRequest('1h', it.endedAt)));
  assert.ok(finishedRows(h).every(row => h.gauges.model(row.dataset.key).answer.bucket.seconds === 300));
  const toggle = h.list.querySelector('.rs-recent-toggle'); toggle.onclick(); await flush();
  const count = h.asked.length; await h.tick(1000);
  assert.equal(h.asked.length, count, 'a finished-only folded section is quiet');
  toggle.onclick(); await flush();
  const equal = fixture({items: [], recent: [FINISHED[0], {...FINISHED[1], endedAt: FINISHED[0].endedAt}]}); await flush();
  assert.equal(fixedRequests(equal).length, 1);
  const folded = fixture({items: [], recent: FINISHED, stored: {pane_running_recent_open: 'false'}}); await flush();
  assert.equal(folded.asked.length, 0);
});

test('finished reads stay serial, a range change cannot land old numbers, and unsupported historical windows leave baselines without affecting running', async () => {
  const h = fixture({items: [ITEMS[2]], recent: FINISHED, heldFixed: true}); await flush();
  assert.equal(fixedRequests(h).length, 1, 'one historical request in flight');
  await h.tick(); assert.equal(fixedRequests(h).length, 1);
  h.gauges.setRange('1h');
  const pending = h.heldFixed; h.heldFixed = null; pending.forEach(resolve => resolve()); await flush();
  for (const row of finishedRows(h)) {
    const model = h.gauges.model(row.dataset.key);
    assert.equal(model.answer.window.to - model.answer.window.from, 3600, 'the old day did not land after the hour choice');
  }
  const old = fixture({items: [ITEMS[2]], recent: FINISHED, oldFixed: true}); await flush();
  assert.equal(gaugeOf(old.list.children[0]).dataset.state, 'data');
  assert.ok(finishedRows(old).every(row => gaugeOf(row).dataset.state === 'error' && gaugeOf(row).dataset.tokens === ''));
  const row = finishedRows(old)[0]; row.querySelector('.rs-span').onpointerenter(); gaugeOf(row).onpointerenter();
  assert.match(old.card.textContent, /historical gauges are not supported/);
  const count = fixedRequests(old).length; await old.tick(10);
  assert.equal(fixedRequests(old).length, count, 'the existing retry delay applies, never a loop');
  const good = fixture({items: [ITEMS[2]], recent: FINISHED}); await flush();
  const tokens = finishedRows(good).map(row => gaugeOf(row).dataset.tokens);
  good.next = true; good.oldFixed = true; await good.tick(65);
  assert.deepEqual(finishedRows(good).map(row => gaugeOf(row).dataset.tokens), tokens, 'a failed later read keeps each finished window’s last good numbers');
});

test('every line starts with its gauge, and one request serves them all', async () => {
  const h = fixture(); await flush();
  assert.equal(h.list.children.length, 5);
  for (const row of h.list.children) {
    assert.deepEqual(row.querySelector('.rs-entry').children.map(c => c.className), ['rs-gauge', 'rs-name', 'rs-progress', 'rs-note', 'rs-span'], 'the gauge at the left, then the name, progress, note and span, inside the entry');
    assert.deepEqual(row.querySelector('.rs-row-marks').children.map(c => c.className), ['rs-state', 'rs-reports'], 'the state and its reports button, in the row marks');
    assert.equal(gaugeOf(row).tag, 'canvas'); assert.equal(gaugeOf(row).getAttribute('role'), 'img');
  }
  assert.deepEqual(h.list.children.map(r => [r.dataset.kind, r.querySelector('.rs-name').textContent, r.querySelector('.rs-state').textContent]),
    [['full', 'Full one', 'busy'], ['quick', 'Quick one', 'busy'], ['quick-worker', 'Inbox-019', 'busy'], ['quick-worker', 'A small job', 'busy'], ['forklift', '🚜 the quick fixture', 'busy']]);
  assert.deepEqual(h.asked, [{schemaVersion: 1, last: 86400, bucket: 3600, gauges: true}], 'one request, for the default range');
  const states = h.list.children.map(r => [gaugeOf(r).dataset.state, Number(gaugeOf(r).dataset.tokens)]);
  assert.deepEqual(states, [['data', DAY.gauges.programs[FULL].tokens], ['data', DAY.gauges.programs[QUICK].tokens], ['data', DAY.gauges.programs['lane:inbox'].tokens + DAY.gauges.sessions.ses_helpjob.tokens],
    ['data', DAY.gauges.sessions.job.tokens], ['data', DAY.gauges.sessions['cc-fork1'].tokens]]);
  assert.equal(gaugeOf(h.list.children[0]).getAttribute('aria-label'), 'Tokens, last 24 h, a bar per 1 h: 1.8 M');
  assert.deepEqual([gaugeOf(h.list.children[0]).style.width, gaugeOf(h.list.children[0]).style.height, gaugeOf(h.list.children[0]).width, gaugeOf(h.list.children[0]).height], ['48px', '14px', 48, 14]);
  assert.equal(h.gauges.state.scale, G.gaugeBars(G.matchEntry(ITEMS[0], DAY), DAY).max);
  for (let n = 0; n < 5; n++) await h.tick();
  assert.equal(h.asked.length, 1, 'the same list and the same build ask nothing more');
});

test('the key over the list: one line, a swatch per seat role that has a pixel in some gauge, the most drawn first, then the range', async () => {
  const h = fixture(); await flush();
  assert.equal(h.key.hidden, false); assert.equal(h.key.parentNode, h.box); assert.ok(h.box.children.indexOf(h.key) < h.box.children.indexOf(h.list));
  const [swatches, note, select] = h.key.children, chip = swatches.children.at(-1), named = swatches.children.slice(0, -1);
  assert.deepEqual([chip.className, chip.hidden], ['rs-key-more', true], 'the +N chip shows only when a role does not fit');
  const shown = named.map(n => [n.dataset.role, n.firstChild.style.background, n.lastChild.textContent]);
  assert.deepEqual(shown.map(s => s[0]).sort(), ['Conductor', 'RECON', 'fork / forklift', 'helper', 'implementer', 'inbox agent', 'quick worker', 'test analyst']);
  const drawn = h.gauges.state.key.map(part => part.pixels);
  assert.deepEqual(shown.map(s => s[0]), h.gauges.state.key.map(part => part.role.key)); assert.deepEqual(drawn, drawn.slice().sort((a, b) => b - a), 'the most drawn first');
  assert.ok(drawn.every(pixels => pixels > 0) && h.gauges.state.unseen.count === 0);
  assert.ok(shown.every(([role, color, label]) => color === G.ROLE_COLORS[role] && label === role));
  assert.deepEqual([note.textContent, note.hidden], ['', true], 'nothing to report: the line is the swatches and the range');
  assert.ok(select.title.includes('Every gauge shares one scale: full bar = ' + C.fmtTokens(h.gauges.state.scale) + ' / 1 h. Ledger through '));
  assert.deepEqual([select.tag, select.value, select.children.map(o => [o.value, o.textContent])], ['select', '24h', [['1h', '1 h'], ['6h', '6 h'], ['24h', '24 h'], ['7d', '7 d'], ['30d', '30 d']]]);
  h.snapshot = {schemaVersion: 1, source: 'live', items: [ITEMS[1]]}; await h.tick();
  assert.deepEqual(swatches.children.filter(n => n.className === 'rs-key-item').map(n => n.dataset.role), shown.map(s => s[0]), 'held rows keep their roles in the key');
  assert.equal(h.gauges.state.scale, G.gaugeBars(G.matchEntry(ITEMS[0], DAY), DAY).max, 'the displayed list keeps its shared scale during the hold');
  await h.tick(30);
  assert.deepEqual(swatches.children.filter(n => n.className === 'rs-key-item').map(n => n.dataset.role).sort(), ['Conductor', 'fork / forklift', 'quick worker'], 'the key names only what the gauges draw');
  assert.equal(h.gauges.state.scale, G.gaugeBars(G.matchEntry(ITEMS[1], DAY), DAY).max, 'and the scale is the listed entries\' own');
  const bare = fixture({withKey: false}); await flush();
  assert.ok(bare.box.children.indexOf(bare.key) === bare.box.children.indexOf(bare.list) - 1, 'a page without the key\'s markup gets it in the same place');
});

test('the range is one choice for every gauge, remembered: another range is one more request, and the gauges take its bars', async () => {
  const h = fixture(); await flush();
  const select = h.key.children[2]; select.value = '1h'; select.onchange(); await flush();
  assert.deepEqual(h.asked.at(-1), {schemaVersion: 1, last: 3600, bucket: 300, gauges: true}); assert.equal(h.asked.length, 2);
  assert.equal(h.storage.data.get('pane_running_gauge_range_v1'), '1h');
  assert.equal(gaugeOf(h.list.children[0]).style.width, '48px', 'twelve bars of four pixels');
  assert.equal(gaugeOf(h.list.children[0]).getAttribute('aria-label'), 'Tokens, last 1 h, a bar per 5 min: ' + C.fmtTokens(A['1h'].gauges.programs[FULL].tokens));
  assert.deepEqual([gaugeOf(h.list.children[4]).dataset.state, gaugeOf(h.list.children[4]).getAttribute('aria-label')], ['empty', 'Tokens, last 1 h, a bar per 5 min: none in this range'], 'the forklift had no round trip in the last hour');
  assert.ok(h.key.children[2].title.includes('full bar = ' + C.fmtTokens(h.gauges.state.scale) + ' / 5 min.'));
  const again = fixture({stored: {pane_running_gauge_range_v1: '7d'}}); await flush();
  assert.deepEqual(again.asked, [{schemaVersion: 1, last: 604800, bucket: 21600, gauges: true}], 'a reload keeps the range');
  assert.equal(again.key.children[2].value, '7d'); assert.equal(gaugeOf(again.list.children[0]).style.width, '56px');
});

test('it follows the ledger: a light check when one is due, the gauges read again only when the build changed', async () => {
  const h = fixture(); await flush();
  for (let n = 0; n < 50; n++) await h.tick();
  assert.equal(h.asked.length, 1, 'under a minute since the reading: nothing asked');
  for (let n = 0; n < 15; n++) await h.tick();
  assert.deepEqual(h.checks(), [C.PROBE], 'a minute on: the Tokens band\'s own small question');
  assert.equal(h.gaugeRequests().length, 1, 'the same build: the gauges are not read again');
  const before = Number(gaugeOf(h.list.children[0]).dataset.tokens);
  h.next = true; for (let n = 0; n < 70; n++) await h.tick();
  assert.equal(h.checks().length, 2); assert.equal(h.gaugeRequests().length, 2, 'another build: one re-read');
  assert.equal(Number(gaugeOf(h.list.children[0]).dataset.tokens), before + 905200);
  assert.equal(h.gauges.state.answer.asOf, A['24h-next'].asOf);
  for (let n = 0; n < 5; n++) await h.tick();
  assert.equal(h.asked.length, 4);
});

test('quiet when hidden: folded, empty, another mode or the tab away, it asks nothing and shows no key', async () => {
  const folded = fixture({stored: {pane_running_strip_open: 'false'}}); await flush();
  for (let n = 0; n < 200; n++) await folded.tick();
  assert.deepEqual([folded.asked.length, folded.key.hidden], [0, true], 'folded: no gauge shows, so nothing is read');
  folded.toggle.onclick(); await flush();
  assert.equal(folded.asked.length, 1, 'unfolded: read at once'); assert.equal(folded.key.hidden, false);
  const empty = fixture({items: []}); for (let n = 0; n < 200; n++) await empty.tick();
  assert.deepEqual([empty.asked.length, empty.key.hidden], [0, true], 'nothing running: nothing to gauge');
  const h = fixture(); await flush();
  h.doc.hidden = true; for (let n = 0; n < 1200; n++) await h.tick();
  assert.equal(h.asked.length, 1, 'the tab away for twenty minutes: no check, no read');
  h.doc.hidden = false; h.next = true; await h.tick(); await h.tick();
  assert.deepEqual([h.checks().length, h.gaugeRequests().length], [1, 2], 'back: one check, and the new build read');
  h.toggle.onclick(); await flush(); for (let n = 0; n < 300; n++) await h.tick();
  assert.equal(h.asked.length, 3, 'folded again: quiet'); assert.equal(h.key.hidden, true);
});

test('one request in flight, a failed read keeps the last good gauges and says so, and a server from before the gauges says it needs its restart', async () => {
  const h = fixture({held: true}); await flush();
  for (let n = 0; n < 5; n++) await h.tick();
  assert.equal(h.asked.length, 1, 'the first read still out: no second one');
  assert.equal(gaugeOf(h.list.children[0]).dataset.state, 'wait'); assert.equal(h.key.children[1].textContent, 'reading the ledger…');
  const release = h.held; h.held = null; release.forEach(resolve => resolve()); await flush();
  assert.equal(gaugeOf(h.list.children[0]).dataset.state, 'data');
  h.fail = true; for (let n = 0; n < 70; n++) await h.tick();
  assert.equal(h.checks().length, 1); assert.deepEqual([h.key.children[1].textContent, h.key.children[1].hidden], ['⚠', false]); assert.match(h.key.children[1].title, /^The last read failed: cannot read the usage ledger/);
  assert.deepEqual([gaugeOf(h.list.children[0]).dataset.state, Number(gaugeOf(h.list.children[0]).dataset.tokens)], ['data', DAY.gauges.programs[FULL].tokens], 'the last good gauges stay');
  for (let n = 0; n < 30; n++) await h.tick();
  assert.equal(h.checks().length, 1, 'a failed check waits a minute');
  for (let n = 0; n < 40; n++) await h.tick();
  assert.equal(h.checks().length, 2);
  h.fail = false; for (let n = 0; n < 70; n++) await h.tick();
  assert.equal(h.key.children[1].dataset.state, 'ok');
  const old = fixture({held: true}); old.old = true; old.held.splice(0).forEach(resolve => resolve()); old.held = null; await flush();
  assert.equal(old.key.children[1].textContent, '⚠ the gauges need the pane server restarted once (it does not answer them yet)');
  assert.equal(old.list.children[0].querySelector('.rs-gauge').dataset.state, 'error'); assert.deepEqual(old.list.children.map(r => r.querySelector('.rs-name').textContent).slice(0, 2), ['Full one', 'Quick one'], 'the list itself is as it was');
  for (let n = 0; n < 59; n++) await old.tick(); assert.equal(old.asked.length, 1);
  for (let n = 0; n < 5; n++) await old.tick(); assert.equal(old.asked.length, 2, 'asked again a minute later, never in a loop');
});

test('the pointer on a gauge shows its numbers in the row\'s own hover card; off it, the Programs facts as before; a click still opens the entry', async () => {
  const h = fixture(); await flush();
  const row = h.list.children[0], gauge = gaugeOf(row);
  row.querySelector('.rs-span').onpointerenter(); gauge.onpointerenter();
  assert.equal(h.card.hidden, false);
  const lines = h.card.children.map(c => [c.className, c.textContent]);
  assert.deepEqual(lines[0], ['rs-card-title', 'Full one']);
  assert.match(lines[1][1], /^Tokens · last 24 h, a bar per 1 h · ledger through /);
  assert.match(lines[2][1], /^Total 1\.8 M tokens \(1,761,920, cache reads included\) · \[ap:FULLAA\]$/);
  assert.match(lines[3][1], /^Largest bar: /);
  const grid = h.card.children.find(c => c.className === 'rs-card-roles'), roleRows = grid.children.filter(c => c.className === 'rs-card-role'), modelBars = grid.children.filter(c => c.className === 'rs-card-mbar');
  assert.deepEqual(roleRows.map(c => c.textContent.split(' ')[0]), ['Conductor', 'implementer', 'helper', 'RECON', 'test']);
  assert.equal(modelBars.length, 5, 'a model bar beside every role'); assert.ok(modelBars.some(bar => bar.children[0].style.width === '100.00%'), 'the largest role is a full bar');
  assert.ok(modelBars.every(bar => bar.children[0].children.length > 0 && /by model: /.test(bar.getAttribute('aria-label'))));
  assert.equal(lines.at(-3)[0], 'rs-card-mkey'); assert.match(lines.at(-3)[1], /^Models.*claude-opus-5-5 \d/);
  assert.match(lines.at(-2)[1], /^One scale for every gauge/); assert.deepEqual(lines.at(-1), ['rs-card-foot', 'Click: open it in the Conversation pane']);
  gauge.onpointerleave();
  assert.deepEqual(h.card.children.map(c => c.className).slice(0, 2), ['rs-card-title', 'rs-card-kind']); assert.equal(h.card.children[1].textContent, 'full program · busy', 'the Programs facts again');
  row.onpointerleave(); assert.equal(h.card.hidden, true);
  h.gauges.roles.onpointerenter();          // the key's own hover: every role drawn, with its colour and tokens, and the one scale
  const keyLines = h.card.children.map(c => [c.className, c.textContent]);
  assert.equal(h.card.hidden, false); assert.deepEqual(keyLines[0], ['rs-card-title', 'Token gauges: the key']);
  assert.match(keyLines[1][1], /^Each entry’s tokens over the last 24 h, a bar per 1 h, stacked by seat role · ledger through /);
  assert.match(keyLines[2][1], /^One scale for every gauge: full bar = .* \/ 1 h, the largest bar of any entry listed/);
  assert.deepEqual(keyLines.filter(l => l[0] === 'rs-card-role').map(l => l[1].split(/ \d/)[0]), h.gauges.state.key.map(part => part.role.key));
  assert.deepEqual(keyLines.at(-1), ['rs-card-foot', 'Hover a gauge for one entry’s own numbers.']);
  await h.tick(); assert.equal(h.card.children[0].textContent, 'Token gauges: the key', 'a tick of the list leaves the key\'s hover alone');
  h.gauges.roles.onpointerleave(); assert.equal(h.card.hidden, true);
  row.querySelector('.rs-span').onpointerenter(); h.fire(); assert.equal(h.card.children[1].textContent, 'full program · busy', 'the time widget alone: its Programs facts');
  row.onpointerleave();
  const lost = h.list.children.length; h.snapshot = {schemaVersion: 1, source: 'live', items: [...ITEMS, item('s:cc-none', 'quick-worker', 'Stranger', {sessions: ['cc-none']})]}; await h.tick();
  const stranger = h.list.children[lost]; stranger.querySelector('.rs-span').onpointerenter(); gaugeOf(stranger).onpointerenter();
  assert.equal(gaugeOf(stranger).dataset.state, 'unmatched');
  assert.match(h.card.children[2].textContent, /^Not matched: the ledger holds no round trip of its session in the last 3 days/);
  stranger.onpointerleave();
  row.onclick(); assert.deepEqual(h.opens, ['p:FULLAA'], 'the gauge is part of the line: a click opens the entry');
  h.snapshot = {schemaVersion: 1, source: 'live', items: [ITEMS[1]]}; await h.tick();
  assert.equal(h.list.children[0], row); assert.equal(gaugeOf(row), gauge);
  assert.equal(h.gauges.model('p:FULLAA').item.name, 'Full one', 'a held line keeps its gauge model and last data');
  await h.tick(30);
  assert.equal(h.gauges.model('p:FULLAA'), null, 'a line gone takes its gauge with it'); assert.equal(h.list.children.length, 1);
});
