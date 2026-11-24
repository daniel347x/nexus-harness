// 🧱 The background structure pass (static/structure-pass.js, 🎙 Leg 5 [ap:I6TF1F]) offline: the wording guard (headings,
// splits, merges, formatting, emoji-only lines and capped term fixes pass; any other change of words is refused), anchors
// (exact, whitespace-tolerant, unique, long enough, non-overlapping), application to a draft that grew and changed after
// the pass started, ↶, the lane's triggers (idle time, new settled text, one pass in flight, rescheduling, the per-draft
// cap), the final pass with Send's hold and Send now, and the hazard: a pass never applies while a chunk's Refine runs, so
// that Refine (which applies only to the text it started on) never parks. Also: the standard Refine request is byte for
// byte what main sent before Leg 5, and the structure request carries the normal mode's own system prompt.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const crypto = require('node:crypto');
const statics = path.join(__dirname, '../static');
const read = name => fs.readFileSync(path.join(statics, name), 'utf8');

function load() {
  const ctx = { TextEncoder, TextDecoder, AbortController, DOMException };
  vm.createContext(ctx);
  vm.runInContext(read('refine-defaults.js') + '\n' + read('refine-core.js') + '\n' + read('structure-pass.js'), ctx);
  const parts = vm.runInContext('({system:REFINE_DEFAULT_SYSTEM_PROMPT,context:REFINE_DEFAULT_CONTEXT_PREAMBLE,transcription:REFINE_DEFAULT_TRANSCRIPTION_PREAMBLE,finalfence:REFINE_DEFAULT_FINAL_FENCE})', ctx);
  return { ctx, core: ctx.opcRefineCore, S: ctx.opcStructure, parts };
}
const { core, S, parts, ctx } = load();
const flush = () => new Promise(resolve => setImmediate(resolve));
async function settle(n = 8) { for (let i = 0; i < n; i++) await flush(); }
const plain = x => JSON.parse(JSON.stringify(x));  // arrays from the module's realm, for deepEqual

const DRAFT = [
  '# Dictation by chunks',
  '',
  'So the first thing I want to talk about is the cache and whether it is read on every call.',
  '',
  'It is.',
  '',
  'The second thing is the keyboard button, which should stay big when nothing is recording.',
  '',
  'And the third thing is the menu under my thumb, which must never pick an item by itself.',
].join('\n');

test('the wording guard: headings, splits, merges, formatting and emoji-only lines pass; capped fixes are fixes; any other change of words is refused', () => {
  const same = (a, b) => S.compare(a, b);
  assert.equal(same('The cache is read.', '## Caching\n\nThe cache is read.'), 'same', 'a heading added');
  assert.equal(same('# Old title\n\nThe cache is read.', 'The cache is read.'), 'same', 'a heading removed');
  assert.equal(same('One sentence. Two sentences.', 'One sentence.\n\nTwo sentences.'), 'same', 'a paragraph split');
  assert.equal(same('It is.\n\nAnd it works', 'It is, and it works'), 'same', 'a merge (punctuation and case aside)');
  assert.equal(same('the key point here', 'the **key point** here'), 'same', 'bold');
  assert.equal(same('first thing\nsecond thing', '- first thing\n- second thing'), 'same', 'a list');
  assert.equal(same('first thing\nsecond thing', '1. first thing\n2. second thing'), 'same', 'a numbered list');
  assert.equal(same('All done here.', 'All done here.\n\n🎉🚀'), 'same', 'an emoji-only line added');
  assert.equal(same('All done here.\n\n👍', 'All done here.\n\n✅'), 'same', 'an emoji line changed');
  assert.equal(same('see ap k8 fsev now', 'see [ap:K8FSEV] now'), 'fix', 'a short term');
  assert.equal(same('call phone refine here', 'call `phoneRefine` here'), 'fix');
  assert.equal(same('The cache is read.', 'The cache is always read.'), 'fix', 'one added word is a fix, never "same"');
  assert.equal(same('a b c d e f g', 'a h i j k l g'), 'changed', 'more than four words');
  assert.equal(same('The cache is read on every call. More text here.', '# The cache is read on every call\n\nMore text here.'), 'changed', 'his words moved into a heading');
  assert.equal(same('The cache is read. More text here.', '# The cache is read\n\nMore text here.'), 'fix', 'four words moved are at most a capped fix, which plan() refuses for any op but fix');
  assert.equal(same('one two three four', 'two one three four'), 'fix', 'a swap is a two-word fix at most');
  assert.ok(S.emojiOnly('🎉 🚀 👍🏽') && S.emojiOnly('👨‍👩‍👧') && !S.emojiOnly('123') && !S.emojiOnly('Done 🎉') && !S.emojiOnly(''));
});

test('anchors and skips: exact or whitespace-tolerant, unique, long enough, inside the guard, non-overlapping, fixes capped', () => {
  const ops = [
    { op: 'heading', find: 'The second thing is the keyboard button', replace: '## The keyboard\n\nThe second thing is the keyboard button' },
    { op: 'paragraph', find: 'every call.\n\nIt is.', replace: 'every call. It is.' },
    { op: 'paragraph', find: 'every   call.\n\nIt is', replace: 'every call. It is' },  // overlaps the merge above
    { op: 'format', find: 'thing', replace: '**thing**' },                              // too short
    { op: 'format', find: 'the menu under my thumb, which', replace: 'the menu under my thumb which never' },  // words change, not a fix
    { op: 'fix', find: 'which must never pick an item by itself', replace: 'which must never pick one by itself' },
    { op: 'heading', find: 'not in the draft at all here', replace: '## X\n\nnot in the draft at all here' },
  ];
  const { edits, skipped } = S.plan(DRAFT, ops);
  assert.deepEqual(plain(edits.map(e => e.op)), ['paragraph', 'heading', 'fix']);
  assert.deepEqual(plain(skipped.map(s => s.why)), ['overlaps another', 'anchor too short', 'would change words', 'passage changed']);
  const loose = S.plan(DRAFT, [{ op: 'paragraph', find: 'every call.\n\n\nIt is.', replace: 'every call. It is.' }]);
  assert.equal(loose.edits.length, 1, 'a whitespace difference still finds the passage');
  const twice = S.plan(DRAFT + '\n\nThe second thing is the keyboard button, again.', [ops[0]]);
  assert.deepEqual(plain(twice.skipped.map(s => s.why)), ['not unique']);
  const fixes = S.plan('alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike november oscar papa',
    ['alpha bravo charlie delta', 'echo foxtrot golf hotel', 'india juliet kilo lima', 'mike november oscar papa']
      .map(find => ({ op: 'fix', find, replace: find.replace(/^\w+/, 'X') })));
  assert.equal(fixes.edits.length, 3, 'at most three fixes a pass');
  assert.equal(S.parseOps('Here you go:\n[{"op":"heading","find":"a","replace":"b"}, {"find":1}, {"op":"x","find":"c","replace":"d"}]').length, 2);
  assert.equal(S.parseOps('no list at all'), null);
  assert.deepEqual(plain(S.parseOps('[]')), []);
});

test('applied to a draft that grew and changed after the pass read it: untouched passages take their edits, the caret follows, his edit makes its op miss, new chunks are left alone', () => {
  const seen = DRAFT;
  const ops = [
    { op: 'heading', find: 'So the first thing I want to talk about', replace: '## Caching\n\nSo the first thing I want to talk about' },
    { op: 'heading', find: 'The second thing is the keyboard button', replace: '## The keyboard\n\nThe second thing is the keyboard button' },
    { op: 'format', find: 'which must never pick an item by itself', replace: 'which must *never* pick an item by itself' },
  ];
  // Since the pass read it: Dan typed in the second paragraph, and a refined chunk landed below.
  const live = seen.replace('keyboard button', 'big keyboard button') + '\n\nA fourth chunk that the pass never saw, with the same words: which must never pick an item by itself.';
  const { edits, skipped } = S.plan(live, ops);
  assert.deepEqual(plain(edits.map(e => e.op)), ['heading']);
  assert.deepEqual(plain(skipped.map(s => s.why)), ['passage changed', 'not unique']);
  const caret = live.indexOf('A fourth chunk'), out = S.apply(live, edits);
  assert.ok(out.text.startsWith('# Dictation by chunks\n\n## Caching\n\nSo the first thing'));
  assert.equal(out.text.slice(out.map(caret), out.map(caret) + 14), 'A fourth chunk', 'the caret keeps its place');
  assert.ok(out.text.endsWith('A fourth chunk that the pass never saw, with the same words: which must never pick an item by itself.'));
  assert.deepEqual(plain(out.ranges.map(r => out.text.slice(r.start, r.start + 10))), ['## Caching']);
  // ↶: the text from before the pass, with what landed after it kept.
  const record = { before: live, after: out.text };
  assert.equal(S.undo(out.text, record), live);
  assert.equal(S.undo(out.text + '\n\nAnother chunk.', record), live + '\n\nAnother chunk.');
  assert.equal(S.undo(out.text.replace('Caching', 'Cache'), record), null, 'once he edited above, ↶ says it no longer applies');
});

// A lane over one fake draft with a virtual clock; request answers are scripted.
function rig({ replies = [], chunk = null } = {}) {
  let clock = 0;
  const timers = [], log = { requests: [], writes: [], applied: [], notes: [] };
  const api = {
    setTimeout: (fn, ms) => { const t = { fn, at: clock + ms }; timers.push(t); return t; },
    clearTimeout: t => { if (t) t.cleared = true; },
  };
  const advance = async ms => {
    const end = clock + ms;
    for (;;) {
      const due = timers.filter(t => !t.cleared && t.at <= end).sort((a, b) => a.at - b.at)[0];
      if (!due) break;
      clock = Math.max(clock, due.at); due.cleared = true; due.fn(); await settle();
    }
    clock = end; await settle();
  };
  const r = { draft: '', busy: false, log, advance, now: () => clock };
  const queue = [...replies];
  r.lane = S.lane({ timers: api, now: () => clock, active: () => 'd1', text: id => id === 'd1' ? r.draft : null, busy: () => r.busy,
    write: (id, text) => { r.draft = text; log.writes.push(text); },
    request: (id, text, signal) => {
      log.requests.push({ text, at: clock });
      const reply = queue.shift() || { ms: 1000, ops: [] };
      return new Promise((resolve, reject) => {
        api.setTimeout(() => resolve({ text: JSON.stringify(typeof reply.ops === 'function' ? reply.ops(text) : reply.ops) }), reply.ms);
        signal.addEventListener('abort', () => reject(new Error('aborted')));
      });
    },
    applied: (id, info) => log.applied.push(info), say: (text) => log.notes.push(text) });
  return r;
}
let tag = 0;
const long = n => { const t = 'T' + (tag++); return Array.from({ length: n }, (_, i) => 'Sentence ' + t + ' number ' + i + ' goes on for a while about the topic at hand.').join(' '); };
const headingOp = text => [{ op: 'heading', find: text.slice(0, 40), replace: '## Topic\n\n' + text.slice(0, 40) }];

test('triggers: a pass only after the idle time with enough new settled text, one in flight, rescheduled after it lands, capped per draft', async () => {
  const r = rig({ replies: [{ ms: 4000, ops: headingOp }, { ms: 500, ops: [] }] });
  r.draft = 'Short.'; r.lane.landed('d1'); await r.advance(20000);
  assert.equal(r.log.requests.length, 0, 'too little text');
  r.draft = long(6); r.lane.landed('d1'); await r.advance(S.IDLE_MS - 500);
  assert.equal(r.log.requests.length, 0, 'not before the idle time');
  await r.advance(1000);
  assert.equal(r.log.requests.length, 1, 'then one pass');
  r.draft += ' ' + long(6); r.lane.landed('d1'); await r.advance(S.IDLE_MS + 500);
  assert.equal(r.log.requests.length, 1, 'never a second pass while one is in flight, nor a restart');
  await r.advance(3000);
  assert.equal(r.log.applied.length, 1, 'the first pass applied');
  assert.ok(r.draft.startsWith('## Topic\n\n'));
  await r.advance(S.IDLE_MS + 1000);
  assert.equal(r.log.requests.length, 2, 'rescheduled for the text that came while it ran');
  const c = rig();
  for (let i = 0; i < S.MAX_PASSES + 3; i++) { c.draft += ' ' + long(5); c.lane.landed('d1'); await c.advance(S.IDLE_MS + 2000); }
  assert.equal(c.log.requests.length, S.MAX_PASSES, 'the per-draft cap');
  const b = rig(); b.busy = true; b.draft = long(8); b.lane.landed('d1'); await b.advance(S.IDLE_MS * 3);
  assert.equal(b.log.requests.length, 0, 'never while a chunk or Refine is busy');
  b.busy = false; await b.advance(1500);
  assert.equal(b.log.requests.length, 1, 'once it is idle');
});

test('the hazard: a slow chunk Refine, a pass, a fast second chunk: the pass waits until no Refine runs, nothing parks or moves', async () => {
  // The chunk lane's own rule (phoneRefine): a Refine applies only if the draft is still the text it started on.
  const r = rig({ replies: [{ ms: 2000, ops: text => [{ op: 'heading', find: text.slice(0, 30), replace: '## Opening\n\n' + text.slice(0, 30) }] }] });
  const parked = [];
  async function chunk(raw, refined, ms) {  // deliverDictated: append, then Refine the chunk, busy throughout
    r.busy = true; const base = r.draft.replace(/\s+$/, ''); r.draft = (base ? base + '\n\n' : '') + raw; const started = r.draft;
    await r.advance(ms);
    if (r.draft === started) r.draft = started.slice(0, started.length - raw.length) + refined; else parked.push(refined);
    r.busy = false; r.lane.landed('d1');
  }
  r.draft = long(6);
  r.lane.landed('d1'); await r.advance(S.IDLE_MS + 100);                 // the pass starts on the settled draft
  assert.equal(r.log.requests.length, 1);
  await chunk('second chunk raw um', 'Second chunk, refined.', 5000);     // slow: the pass comes back meanwhile
  assert.equal(r.log.applied.length, 1, 'applied once the chunk lane was idle');
  await chunk('third chunk raw', 'Third chunk, refined.', 300);
  assert.deepEqual(parked, [], 'no chunk Refine ever found its draft changed under it');
  assert.ok(r.draft.startsWith('## Opening\n\nSentence T'));
  assert.ok(r.draft.endsWith('Second chunk, refined.\n\nThird chunk, refined.'), 'both chunks in order, refined');
  // And a pass that comes back during a Refine waits: nothing written while busy.
  const w = rig({ replies: [{ ms: 1000, ops: headingOp }] });
  w.draft = long(6); w.lane.landed('d1'); await w.advance(S.IDLE_MS + 100);
  w.busy = true; const before = w.draft; await w.advance(5000);
  assert.equal(w.draft, before, 'held while busy'); assert.equal(w.log.writes.length, 0);
  w.busy = false; await w.advance(400);
  assert.equal(w.log.writes.length, 1, 'applied as soon as it was idle');
});

test('the final pass: after the one in flight, over the whole draft; Send waits for it, Send now ends the wait and drops the pass; ↶', async () => {
  const r = rig({ replies: [{ ms: 3000, ops: [] }, { ms: 2000, ops: headingOp }] });
  r.draft = long(6); r.lane.landed('d1'); await r.advance(S.IDLE_MS + 100);
  r.draft += ' ' + long(1);
  const final = r.lane.finalPass('d1');
  await r.advance(2000);
  assert.equal(r.log.requests.length, 1, 'the final pass waits for the pass in flight, never restarting it');
  const held = r.lane.hold('d1');
  assert.ok(held && held.left >= 1000, 'Send would wait, with an estimate');
  await r.advance(3500);
  assert.equal(r.log.requests.length, 2, 'then runs over the whole draft');
  assert.equal(r.log.requests[1].text, r.draft.replace(/^## Topic\n\n/, ''));
  await r.advance(2000); assert.equal((await final).outcome, 'applied');
  assert.equal(await held.wait, 'done');
  assert.ok(r.lane.canUndo('d1')); assert.equal(r.lane.undo('d1'), true); assert.ok(!r.draft.startsWith('## Topic'));
  const again = r.lane.finalPass('d1'); await r.advance(1500);
  assert.equal((await again).outcome, 'none', 'after ↶ the text differs from what the pass left, so the final pass runs again');
  assert.equal(r.log.requests.length, 3);
  const s = rig({ replies: [{ ms: 5000, ops: headingOp }] });
  s.draft = long(6);
  const pass = s.lane.finalPass('d1'); await s.advance(100);
  const wait = s.lane.hold('d1'); wait.sendNow(); s.lane.forget('d1');
  assert.equal(await wait.wait, 'now');
  await s.advance(6000);
  assert.equal((await pass).outcome, 'cancelled'); assert.equal(s.log.writes.length, 0, 'nothing lands on a draft being sent');
  assert.equal((await rig().lane.finalPass('d1')).outcome, 'current', 'an empty draft needs no pass');
});

// The standard Refine's exact request (built request and HTTP body), hashed; recorded on main c453bfa0 before Leg 5.
const GOLDEN = { whole: '810c70b8cfe2eb5b', chunk: 'f63e02527cdff146', reply: '7b048dadb78bad10', note: '0bec2c10aab0ded1', view: 'a680abf8e285d7ca' };
test('the standard Refine request is byte for byte what main sent before the structure pass', async () => {
  const fresh = load(), c = fresh.core, p = fresh.parts;
  const turns = ['[USER]\nPlease look at the cache.', '[ASSISTANT]\nThe cache reads 97% from the second call 😀.', '[USER]\nGood; now the structure pass.'];
  let end = 0; const historyBoundaries = turns.map((t, i) => ({ id: 'm' + i, end: end += (i ? 7 : 0) + t.length }));
  const history = turns.join('\n\n---\n\n');
  const cases = {
    whole: { transcription: 'so um the next thing is the structure pass', parts: p, history, historyBoundaries },
    chunk: { transcription: 'and a second chunk here', parts: p, history, historyBoundaries, draftBefore: '# Title\n\nThe first chunk, refined.\n\n', draftAfter: '' },
    reply: { transcription: 'reply words', parts: p, history, historyBoundaries, ...c.replyContext({ turn: turns[1], after: turns[2] }) },
    note: { transcription: 'note words', parts: p, history, historyBoundaries, ...c.noteContext({ item: turns[1], after: turns[2], kind: 'item' }) },
    view: { transcription: 'view note', parts: p, history: '', historyBoundaries: [], ...c.noteContext({ item: '', after: '', kind: 'session' }) },
  };
  for (const [name, input] of Object.entries(cases)) {
    const request = c.buildRequest(input);
    let body = null;
    await c.callOnce({ provider: 'anthropic', model: 'claude-opus-5-5', apiKey: 'golden-not-a-key', thinking: 'medium', system: request.system, user: request.user,
      anthropicUser: request.anthropicUser, routerCache: true, cacheKey: 'golden:' + name, now: () => 1000,
      fetch: async (_u, init) => { body = init.body; throw Object.assign(new Error('stop'), { status: 400 }); } }).catch(() => {});
    assert.equal(crypto.createHash('sha256').update(JSON.stringify(request) + '\u0000' + body).digest('hex').slice(0, 16), GOLDEN[name], name);
  }
});

test('the structure request: the normal mode\'s own system prompt (an override too), then the history, then STRUCTURE MODE, all cached; the draft after', () => {
  const turns = ['[USER]\nHello there, a long enough turn.', '[ASSISTANT]\nAnd an answer to it.'];
  let end = 0; const historyBoundaries = turns.map((t, i) => ({ id: 'm' + i, end: end += (i ? 7 : 0) + t.length }));
  const override = { ...parts, system: 'MY OWN SAVED SYSTEM PROMPT' };
  for (const set of [parts, override]) {
    const req = S.request({ core, parts: set, history: turns.join('\n\n---\n\n'), historyBoundaries, draft: 'The draft text.' });
    assert.equal(req.system, set.system, 'the very system prompt the normal mode sends');
    const marks = req.anthropicUser.flatMap((b, i) => b.cache_control ? [i] : []);
    assert.equal(marks.length, 1);
    const head = req.anthropicUser.slice(0, marks[0] + 1).map(b => b.text).join('');
    assert.ok(head.includes('Hello there') && head.endsWith(vm.runInContext('REFINE_STRUCTURE_MODE_PREAMBLE', ctx)), 'history and STRUCTURE MODE cached');
    assert.ok(!head.includes('The draft text.') && req.user.includes('<draft>\nThe draft text.\n</draft>'), 'the draft after the cached prefix');
    assert.ok(req.user.endsWith(vm.runInContext('REFINE_STRUCTURE_FINAL_FENCE', ctx)));
  }
  const bare = S.request({ core, parts, history: '', historyBoundaries: [], draft: 'A View note.' });
  assert.equal(bare.anthropicUser.filter(b => b.cache_control).length, 1, 'without a conversation, STRUCTURE MODE still caches with the system prompt');
});
