// 🧱 The background structure pass (static/structure-pass.js, 🎙 Leg 5 [ap:I6TF1F]) offline: the wording guard (headings,
// splits, merges, formatting, emoji-only lines and capped term fixes pass; any other change of words is refused), anchors
// (exact, whitespace-tolerant, unique, long enough, non-overlapping), application to a draft that grew and changed after
// the pass started, ↶, the lane's triggers (idle time, new settled text, one pass in flight, rescheduling, the per-draft
// cap, a draft cleared by hand counting afresh), the final pass with Send's hold and Send now, and the hazard: a pass never
// applies while a chunk's Refine runs, so that Refine (which applies only to the text it started on) never parks. With the
// real 🎙 (dictation.js) wired as m.js wires it: a pass runs while the microphone keeps recording, what Dan saw (a long
// untapped chunk is audio, not text, until the tap), one final pass at every finish whatever the length, and the gate
// before a Send (opcStructure.gate: ✕ Cancel send in its three paths, nothing sent). Also: the standard Refine request is
// byte for byte what main sent before Leg 5, and the structure request carries the normal mode's own system prompt.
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

// Leg 11 (Dan): text that clearly never got refined may be refined as a whole passage, under its own looser check.
const RAW = 'so um the next thing I want to look at is ap k 8 f s e v which is the engine room map and like the function phone refine in m dot js you know it reads the passage first and then it calls the provider and I mean the cache is read every time so that is fine';
const CLEAN = 'The next thing I want to look at is [ap:K8FSEV], which is the Engine Room map, and the function `phoneRefine` in `m.js`: it reads the passage first, and then it calls the provider.\n\nThe cache is read every time, so that is fine.';
test('the refine op: a clearly unrefined passage (an AP-ID spelled out, a symbol spoken, tics, one big paragraph) is cleaned whole under its own check; the strict guard still holds every other op', () => {
  const draft = DRAFT + '\n\n' + RAW;
  const ok = S.plan(draft, [{ op: 'refine', find: RAW, replace: CLEAN }]);
  assert.deepEqual(plain(ok.edits.map(e => e.op)), ['refine'], 'its own check lets the cleanup through');
  assert.ok(S.apply(draft, ok.edits).text.endsWith(CLEAN));
  assert.equal(S.summary(ok.edits), '1 unrefined passage refined');
  assert.deepEqual(plain(S.plan(draft, [{ op: 'format', find: RAW, replace: CLEAN }]).skipped.map(s => s.why)), ['would change words'],
    'the same edit under any other op meets the strict guard');
  const dropped = CLEAN.replace(' it reads the passage first, and then it calls the provider.', '');  // a whole point gone
  assert.deepEqual(plain(S.plan(draft, [{ op: 'refine', find: RAW, replace: dropped }]).skipped.map(s => s.why)), ['refine changed too much'], 'his meaning kept');
  const added = CLEAN + ' Also we should rewrite the whole cache layer next week with a new design and new tests.';
  assert.deepEqual(plain(S.plan(draft, [{ op: 'refine', find: RAW, replace: added }]).skipped.map(s => s.why)), ['refine changed too much'], 'almost no new words');
  assert.equal(S.refineCheck(RAW, CLEAN), 'ok');
  // At most half the draft per pass: a draft that is all unrefined text is a job for Refine, not the pass.
  assert.deepEqual(plain(S.plan(RAW, [{ op: 'refine', find: RAW, replace: CLEAN }]).skipped.map(s => s.why)), ['refine over its share of the draft']);
  assert.deepEqual(plain(S.plan(draft, [{ op: 'refine', find: 'so um the next thing', replace: 'The next thing' }]).skipped.map(s => s.why)), ['anchor too short'], 'a passage, never a phrase');
  assert.equal(S.parseOps('[{"op":"refine","find":"a b","replace":"c"}]')[0].op, 'refine', 'parsed as its own kind');
  // STRUCTURE MODE carries Dan's caveat, and the fence lists the op.
  const mode = vm.runInContext('REFINE_STRUCTURE_MODE_PREAMBLE', ctx), fence = vm.runInContext('REFINE_STRUCTURE_FINAL_FENCE', ctx);
  assert.match(mode, /"refine": ONLY for text that, in your best judgment, clearly never got refined at all/);
  assert.match(mode, /Anchor Point IDs spelled out.*\n?.*symbol/s); assert.match(mode, /verbal tics/); assert.match(mode, /no\s+paragraph breaks/);
  assert.match(fence, /"fix", "refine"/);
});

// Leg 13 (Dan spells AP-IDs in the NATO alphabet): a spelled handle the replacement writes counts on neither side.
const SPOKEN = 'Oops, that was actually Anchor Point Kilo Mike Romeo Alpha Bravo Nine';
const WRITTEN = 'Oops, that was actually [ap:KMRAB9]';
test('the refine op and spelling: Dan\'s NATO-spelled AP-ID becomes its handle; a handle that does not match what he spelled, or a dropped sentence, still fails; every other op keeps the strict guard', () => {
  assert.equal(S.refineCheck(SPOKEN, WRITTEN), 'ok', 'Dan\'s pair: the spelled letters and digits are the handle\'s, in order');
  const draft = DRAFT + '\n\n' + SPOKEN;
  const ok = S.plan(draft, [{ op: 'refine', find: SPOKEN, replace: WRITTEN }]);
  assert.deepEqual(plain(ok.edits.map(e => e.op)), ['refine']);
  assert.ok(S.apply(draft, ok.edits).text.endsWith('\n\n' + WRITTEN), 'the AP-ID lands as its handle, not spelled out');
  // A handle whose characters are not what he spelled: his spelled words count as ever, and the edit is skipped.
  for (const wrong of ['[ap:KMRAB8]', '[ap:MKRAB9]', '[ap:KMRAB]', '[ap:KMRAB99]'])
    assert.equal(S.refineCheck(SPOKEN, WRITTEN.replace('[ap:KMRAB9]', wrong)), 'changed', wrong + ' does not match the spelling');
  assert.deepEqual(plain(S.plan(draft, [{ op: 'refine', find: SPOKEN, replace: WRITTEN.replace('9]', '8]') }]).skipped.map(s => s.why)), ['refine changed too much']);
  // A dropped sentence still fails, the handle written or not.
  const longer = SPOKEN + ', and the second pass should read the whole draft again before it sends anything to the Manager.';
  assert.equal(S.refineCheck(longer, WRITTEN + ', and the second pass should read the whole draft again before it sends anything to the Manager.'), 'ok');
  assert.equal(S.refineCheck(longer, WRITTEN + '.'), 'changed', 'the second sentence dropped');
  // The other ways he spells: numerals, single letters, "x ray", "anchor point ID", two handles in one passage.
  assert.equal(S.refineCheck('Oops, that was actually anchor point kilo mike romeo alpha bravo 9', WRITTEN), 'ok');
  assert.equal(S.refineCheck('Oops, that was actually anchor point K M R A B 9', WRITTEN), 'ok');
  assert.equal(S.refineCheck('Oops, that was actually anchor point KMRAB9', WRITTEN), 'ok', 'already one word: "anchor point" announced it');
  assert.equal(S.refineCheck('Then read anchor point ID x ray zulu one two delta echo first', 'Then read [ap:XZ12DE] first'), 'ok');
  assert.equal(S.refineCheck('Compare anchor point kilo eight foxtrot sierra echo victor with anchor point golf oscar kilo two november zulu please',
    'Compare [ap:K8FSEV] with [ap:GOK2NZ] please'), 'ok');
  assert.equal(S.refineCheck('Compare anchor point kilo eight foxtrot sierra echo victor with anchor point golf oscar kilo two november zulu please',
    'Compare [ap:K8FSEV] with [ap:GOK2NX] please'), 'changed', 'the second handle does not match');
  // A symbol name spoken and written in backticks is the same kind of token.
  assert.equal(S.refineCheck('so the function build context in app dot js reads the whole draft before it calls the provider',
    'The function `buildContext` in `app.js` reads the whole draft before it calls the provider.'), 'ok');
  // Every other op keeps the strict guard: the same spelled handle as a heading, format or fix is refused.
  for (const op of ['format', 'fix', 'paragraph'])
    assert.deepEqual(plain(S.plan(draft, [{ op, find: SPOKEN, replace: WRITTEN }]).skipped.map(s => s.why)), ['would change words'], op);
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

test('a draft cleared or replaced by hand, then dictated into again, counts its new text and its passes afresh', async () => {
  const r = rig({ replies: [{ ms: 500, ops: headingOp }] });
  r.draft = long(6); r.lane.landed('d1'); await r.advance(S.IDLE_MS + 1000);
  assert.equal(r.log.applied.length, 1);
  r.draft = long(7); r.lane.landed('d1'); await r.advance(S.IDLE_MS + 1000);  // new words, a little longer than the old draft
  assert.equal(r.log.requests.length, 2, 'new words count as new even though the draft is no shorter');
  r.draft += '\n\nA short chunk.'; r.lane.landed('d1'); await r.advance(S.IDLE_MS + 1000);
  assert.equal(r.log.requests.length, 2, 'an ordinary append is still measured from the last pass');
  const c = rig();
  for (let i = 0; i < S.MAX_PASSES; i++) { c.draft += ' ' + long(5); c.lane.landed('d1'); await c.advance(S.IDLE_MS + 2000); }
  assert.equal(c.log.requests.length, S.MAX_PASSES, 'the cap reached');
  c.draft = long(5); c.lane.landed('d1'); await c.advance(S.IDLE_MS + 2000);   // cleared, then one new chunk
  assert.equal(c.log.requests.length, S.MAX_PASSES + 1, 'a new dictation in the cleared draft gets its passes again');
});

// 🎙 (dictation.js) and the lane together, wired as m.js wires them, over fake browser audio, fetch and one virtual clock.
// deliverDictated appends each chunk after a blank line and runs that chunk's own Refine, which applies only to the text it
// started on; the lane is busy only while a chunk lands and refines (m.js structureBusy: also a Refine or a Send on that
// draft), never because the microphone records; Finish runs the final pass, and Finish and send waits for it (sendDictated).
const refined = text => text.replace(/ um\b/g, '');
function recordingRig({ transcripts = [], passes = [], refineMs = 2000 } = {}) {
  let clock = 0, node = null;
  const timers = [], log = { requests: [], applied: [], delivered: [], parked: [], sends: [], gum: 0, bars: [] };
  const api = {
    setTimeout: (fn, ms) => { const t = { fn, at: clock + ms, once: true }; timers.push(t); return t; },
    clearTimeout: t => { if (t) t.cleared = true; },
    setInterval: (fn, ms) => { const t = { fn, at: clock + ms, every: ms }; timers.push(t); return t; },
    clearInterval: t => { if (t) t.cleared = true; },
  };
  const advance = async ms => {
    const end = clock + ms;
    for (;;) {
      const due = timers.filter(t => !t.cleared && t.at <= end).sort((a, b) => a.at - b.at)[0];
      if (!due) break;
      clock = Math.max(clock, due.at);
      if (due.once) due.cleared = true; else due.at += due.every;
      due.fn(); await settle();
    }
    clock = end; await settle();
  };
  const later = ms => new Promise(done => api.setTimeout(done, ms));
  class Context {
    constructor() { this.state = 'running'; this.destination = {}; this.audioWorklet = { addModule: async () => {} }; }
    resume() { return Promise.resolve(); }
    createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
    createGain() { return { gain: { value: 1 }, connect() {}, disconnect() {} }; }
    close() { return Promise.resolve(); }
  }
  class Node {
    constructor() { node = this; this.port = { postMessage: msg => { if (msg === 'flush') queueMicrotask(() => this.port.onmessage?.({ data: 'done' })); }, onmessage: null }; }
    connect() {} disconnect() {}
  }
  const media = { getUserMedia: async () => { log.gum++; const track = { stop() {}, addEventListener() {} }; return { getTracks: () => [track], getAudioTracks: () => [track] }; } };
  const element = () => ({ dataset: {}, hidden: false, textContent: '', title: '', handlers: {}, setAttribute() {},
    addEventListener(type, fn) { (this.handlers[type] ||= []).push(fn); },
    fire(type) { const e = { type, target: this, pointerId: 1, pointerType: 'touch', clientX: 10, clientY: 10, preventDefault() {} }; for (const fn of this.handlers[type] || []) fn(e); } });
  const dctx = vm.createContext({ performance: { now: () => clock }, document: { hidden: false, addEventListener() {} }, confirm: () => true,
    queueMicrotask, Uint8Array, Int16Array, ArrayBuffer, DataView, addEventListener() {} });
  vm.runInContext(read('dictation.js'), dctx);
  const r = { draft: '', chunking: 0, log, advance, refineMs };
  const said = [...transcripts], answers = [...passes];
  r.lane = S.lane({ timers: api, now: () => clock, active: () => 'd1', text: id => id === 'd1' ? r.draft : null, busy: () => r.chunking > 0,
    write: (id, text) => { r.draft = text; },
    request: (id, text, signal) => {
      log.requests.push({ text, at: clock, recording: r.recorder.state() });
      const reply = answers.shift() || { ms: 3000, ops: [] };
      return new Promise((resolve, reject) => {
        api.setTimeout(() => resolve({ text: JSON.stringify(typeof reply.ops === 'function' ? reply.ops(text) : reply.ops) }), reply.ms);
        signal.addEventListener('abort', () => reject(new Error('aborted')));
      });
    },
    applied: (id, info) => log.applied.push({ at: clock, recording: r.recorder.state(), final: info.final }), say: () => {} });
  // The wait before a Send, as m.js wires it (sendGate): its bar and its ✕ Cancel send (r.shown), Send through send().
  r.gate = S.gate({ lane: r.lane, timers: api, now: () => clock, bar: text => { if (text) log.bars.push(text); }, show: p => { r.shown = !!p; }, say: () => {} });
  const sent = () => { log.sends.push({ at: clock, draft: r.draft }); return 'sent'; };
  r.rowSend = () => r.gate.send('d1', sent);  // the row's Send (sendWithStructure)
  r.x = () => r.gate.cancel();               // a press on ✕ Cancel send
  async function deliver(text, id) {  // m.js deliverDictated
    r.chunking++;
    try {
      const before = r.draft.replace(/\s+$/, ''), started = (before ? before + '\n\n' : '') + text;
      r.draft = started; log.delivered.push({ text, at: clock });
      await later(refineMs);  // the chunk's own Refine (phoneRefine): it applies only to the text it started on
      if (r.draft !== started) { log.parked.push(text); return 'discarded'; }
      r.draft = started.slice(0, started.length - text.length) + refined(text); return 'applied';
    } finally { r.chunking--; r.lane.landed(id); }
  }
  const button = element(), pause = element(), root = Object.assign(element(), { hidden: true, contains: () => false });
  r.menu = { root, finish: element(), send: element(), cancel: element() };
  r.recorder = dctx.opcDictation.create({ button, pauseButton: pause, deliver, draftId: () => 'd1', menu: r.menu,
    finished: id => void r.lane.finalPass(id),                                   // every finish that sends nothing
    send: id => r.gate.dictated(id, sent),                                       // sendDictated
    pending: (id, on) => r.gate.chunks(id, on, () => r.recorder.cancelSend()),  // dictationPending
    timers: api, now: () => clock, mediaDevices: media, AudioContext: Context, AudioWorkletNode: Node,
    fetch: async () => { const next = said.shift() || { text: 'more words', ms: 1000 }; await later(next.ms);
      return { ok: true, status: 200, json: async () => ({ text: next.text, seconds: 1 }) }; } });
  const press = async el => { el.fire('pointerdown'); el.fire('pointerup'); el.fire('click'); await settle(); };
  // The big button (start · ⏸ · ▶); the one beside the box (⏎ a chunk · 📤 Finish and send; held, the finish menu).
  r.tap = () => press(button); r.side = () => press(pause);
  r.sideHold = async () => { pause.fire('pointerdown'); await advance(600); pause.fire('pointerup'); pause.fire('click'); await settle(); };
  r.choose = async item => { root.fire('pointerdown'); item.fire('click'); await settle(); };
  // Live samples, never exact zeros: a real microphone always carries its noise floor, and dictation.js takes 2 s of exact
  // zeros for a dead stream (Leg 11).
  r.talk = seconds => { node.port.onmessage?.({ data: { rate: 16000 } }); node.port.onmessage?.({ data: Int16Array.from({ length: 16000 * seconds }, (_, i) => (i % 97) - 48 || 1) }); };
  return r;
}

test('while 🎙 keeps recording, a pass runs about 9 s after a chunk lands and is refined, over the settled text; the next chunk then lands after it, in order', async () => {
  const first = long(6) + ' um', second = long(5) + ' um';
  const r = recordingRig({ transcripts: [{ text: first, ms: 1500 }, { text: second, ms: 1500 }], passes: [{ ms: 3000, ops: headingOp }] });
  await r.tap(); r.talk(5); await r.advance(5000);
  await r.side();                                                        // ⏎: chunk 1
  for (let s = 0; s < 60; s++) { r.talk(1); await r.advance(1000); }   // he keeps talking for a minute
  assert.equal(r.recorder.state(), 'recording');
  const landed = r.log.delivered[0].at + r.refineMs, pass = r.log.requests[0];
  assert.equal(r.log.requests.length, 1, 'one pass while the recording went on');
  assert.equal(pass.recording, 'recording', 'a recording is not busy');
  assert.ok(pass.at >= landed + S.IDLE_MS && pass.at < landed + S.IDLE_MS + 1000, 'about 9 s after chunk 1 landed and was refined');
  assert.equal(pass.text, refined(first), 'it read the settled text: chunk 1, refined');
  assert.equal(r.log.applied.length, 1); assert.equal(r.log.applied[0].recording, 'recording', 'and its edits landed while recording');
  await r.side(); await r.advance(4000);                                // ⏎: chunk 2, the minute's words
  assert.deepEqual(r.log.parked, [], 'no chunk Refine found its draft changed under it');
  assert.equal(r.draft, '## Topic\n\n' + refined(first) + '\n\n' + refined(second), 'chunk 2 lands after the structured text, in order, refined');
  await r.advance(S.IDLE_MS + 1000);
  assert.equal(r.log.requests.length, 2, 'and the next pass follows it');
  assert.equal(r.log.requests[1].recording, 'recording', 'still during the recording');
});

test('a chunk tapped while a pass is out lands and is refined first; the pass then edits the settled text only, and nothing parks', async () => {
  const first = long(6) + ' um', second = long(2) + ' um';
  const r = recordingRig({ refineMs: 5000, transcripts: [{ text: first, ms: 1000 }, { text: second, ms: 1000 }], passes: [{ ms: 4000, ops: headingOp }] });
  await r.tap(); r.talk(4); await r.advance(4000);
  await r.side();                                                        // ⏎: chunk 1
  while (!r.log.requests.length) { r.talk(1); await r.advance(1000); }  // until the pass starts
  r.talk(1); await r.side();                                             // ⏎: chunk 2, while the pass is out
  await r.advance(8000);
  assert.equal(r.log.applied.length, 1);
  assert.equal(r.log.applied[0].at, r.log.delivered[1].at + r.refineMs, 'held while chunk 2 refined, applied the moment it landed');
  assert.deepEqual(r.log.parked, []);
  assert.equal(r.draft, '## Topic\n\n' + refined(first) + '\n\n' + refined(second), 'chunk 2 untouched, in order, refined');
  assert.equal(r.recorder.state(), 'recording');
});

test('what Dan saw: short opening sentences, then a minute in one chunk: until the tap the minute is audio, so no pass runs; the final pass at ⏹ structures it all before the Send; the microphone stays held', async () => {
  const opening = 'Okay, testing the structure pass now um', minute = long(8) + ' um';
  const r = recordingRig({ transcripts: [{ text: opening, ms: 1000 }, { text: minute, ms: 2500 }], passes: [{ ms: 4000, ops: headingOp }] });
  await r.tap(); r.talk(3); await r.advance(3000);
  await r.side();                                                        // ⏎: the opening, one short chunk
  for (let s = 0; s < 60; s++) { r.talk(1); await r.advance(1000); }   // then a minute, untapped
  assert.ok(refined(opening).length < S.MIN_NEW);
  assert.equal(r.log.requests.length, 0, 'no pass: the only settled text is the short opening; the minute is not text yet');
  await r.tap();                                                         // ⏸: the minute goes as one chunk
  await r.side();                                                        // 📤: Finish and send
  await r.advance(20000);
  assert.equal(r.log.requests.length, 1, 'one pass: the final one');
  assert.equal(r.log.requests[0].text, refined(opening) + '\n\n' + refined(minute), 'over the whole draft, once the minute is in and refined');
  assert.equal(r.log.applied[0].final, true);
  assert.equal(r.log.sends.length, 1); assert.ok(r.log.sends[0].draft.startsWith('## Topic\n\n'), 'the message goes with its structure');
  await r.tap();
  assert.equal(r.recorder.state(), 'recording');
  assert.equal(r.log.gum, 1, 'Finish and send, the final pass and the Send keep the held microphone: the next recording opens no new one');
});

test('every finish ends in one final pass, whatever the length: a short dictation ended with the hold menu\'s Finish gets it, and a plain Send afterwards sends at once with no further pass', async () => {
  const short = 'A short note for Dan um';
  const r = recordingRig({ transcripts: [{ text: short, ms: 1000 }],
    passes: [{ ms: 3000, ops: [{ op: 'format', find: 'A short note for Dan', replace: '**A short note for Dan**' }] }] });
  await r.tap(); r.talk(2); await r.advance(2000);
  await r.tap();                                                         // ⏸: the only chunk goes
  await r.sideHold(); await r.choose(r.menu.finish);                     // the hold menu's Finish: nothing sent
  await r.advance(8000);
  assert.ok(refined(short).length < S.MIN_NEW);
  assert.equal(r.log.requests.length, 1, 'the final pass ran on a draft under the 250-character minimum');
  assert.equal(r.log.requests[0].text, refined(short));
  assert.equal(r.log.applied.length, 1); assert.equal(r.log.applied[0].final, true);
  assert.equal(r.log.sends.length, 0, 'Finish sends nothing');
  assert.equal(await r.rowSend(), 'sent', 'a plain Send afterwards sends at once');
  assert.equal(r.log.requests.length, 1, 'with no further pass or Refine');
  assert.equal(r.log.sends[0].draft, '**A short note for Dan**');
});

test('✕ Cancel send in each of its three paths: nothing is sent, the draft stays, the chunks still land in order, and the final pass still lands', async () => {
  const first = long(3) + ' um', last = long(3) + ' um';
  // 1 · 📤 tapped while paused, cancelled while its last chunks still come in: a plain Finish from there.
  const a = recordingRig({ refineMs: 3000, transcripts: [{ text: first, ms: 500 }, { text: last, ms: 500 }], passes: [{ ms: 4000, ops: headingOp }] });
  await a.tap(); a.talk(3); await a.advance(3000);
  await a.side();                                                        // ⏎: chunk 1
  a.talk(3); await a.tap();                                              // ⏸: chunk 2
  await a.side();                                                        // 📤: Finish and send, both chunks still out
  assert.equal(a.shown, true, '✕ shows while the last chunks come in');
  assert.equal(a.x(), false, 'a press in its first moments is the tapping finger\'s own: ignored');
  await a.advance(S.GUARD_MS);
  assert.equal(a.x(), true); assert.equal(a.shown, false);
  await a.advance(20000);
  assert.deepEqual(a.log.delivered.map(d => d.text), [first, last], 'the chunks still land, in order');
  assert.deepEqual(a.log.parked, []);
  assert.equal(a.log.sends.length, 0, 'nothing sent');
  assert.equal(a.log.requests.length, 1, 'the final pass still ran, as at a plain Finish');
  assert.equal(a.draft, '## Topic\n\n' + refined(first) + '\n\n' + refined(last), 'and landed: the draft stays, structured');
  // 1 again, cancelled while the final pass holds the Send.
  const b = recordingRig({ transcripts: [{ text: first, ms: 500 }], passes: [{ ms: 5000, ops: headingOp }] });
  await b.tap(); b.talk(3); await b.advance(3000);
  await b.tap(); await b.side();                                         // ⏸, then 📤
  await b.advance(3000);
  assert.equal(b.log.requests.length, 1); assert.equal(b.shown, true, '✕ shows while the final pass holds the Send');
  assert.ok(b.log.bars.some(text => /Structuring the draft/.test(text)));
  assert.equal(b.x(), true);
  await b.advance(6000);
  assert.equal(b.log.sends.length, 0, 'nothing sent'); assert.equal(b.shown, false);
  assert.ok(b.draft.startsWith('## Topic\n\n'), 'the pass still landed');
  // 2 · the hold menu's Finish and send, cancelled while the final pass holds it.
  const c = recordingRig({ transcripts: [{ text: first, ms: 500 }], passes: [{ ms: 5000, ops: headingOp }] });
  await c.tap(); c.talk(3); await c.advance(3000);
  await c.tap(); await c.sideHold(); await c.choose(c.menu.send);
  await c.advance(3000);
  assert.equal(c.shown, true); assert.equal(c.x(), true);
  await c.advance(6000);
  assert.equal(c.log.sends.length, 0); assert.ok(c.draft.startsWith('## Topic\n\n'));
  // 3 · the row's Send, pressed while the final pass of a plain Finish runs, cancelled.
  const d = recordingRig({ transcripts: [{ text: first, ms: 500 }], passes: [{ ms: 5000, ops: headingOp }] });
  await d.tap(); d.talk(3); await d.advance(3000);
  await d.tap(); await d.sideHold(); await d.choose(d.menu.finish);
  await d.advance(3000);
  const send = d.rowSend(); await settle();
  assert.equal(d.shown, true, 'the Send waits for the pass, ✕ beside it');
  await d.advance(S.GUARD_MS);
  assert.equal(d.x(), true);
  assert.equal(await send, 'cancelled');
  await d.advance(6000);
  assert.equal(d.log.sends.length, 0); assert.ok(d.draft.startsWith('## Topic\n\n'), 'the pass still landed');
  assert.equal(await d.rowSend(), 'sent', 'and a Send now goes at once');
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
