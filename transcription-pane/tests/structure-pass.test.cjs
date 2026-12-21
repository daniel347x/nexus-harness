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

test('the wording guard (structure edits only): headings, splits, merges, formatting and emoji-only lines pass; any change of words is "changed"', () => {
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
  assert.equal(same('see ap k8 fsev now', 'see [ap:K8FSEV] now'), 'changed', 'a term written (Leg 17: same or changed only)');
  assert.equal(same('call phone refine here', 'call `phoneRefine` here'), 'changed');
  assert.equal(same('The cache is read.', 'The cache is always read.'), 'changed', 'one added word is never "same"');
  assert.equal(same('a b c d e f g', 'a h i j k l g'), 'changed', 'more than four words');
  assert.equal(same('The cache is read on every call. More text here.', '# The cache is read on every call\n\nMore text here.'), 'changed', 'his words moved into a heading');
  assert.equal(same('The cache is read. More text here.', '# The cache is read\n\nMore text here.'), 'changed', 'four words moved into a heading');
  assert.equal(same('one two three four', 'two one three four'), 'changed', 'a swap');
  assert.ok(S.emojiOnly('🎉 🚀 👍🏽') && S.emojiOnly('👨‍👩‍👧') && !S.emojiOnly('123') && !S.emojiOnly('Done 🎉') && !S.emojiOnly(''));
});

test('anchors and skips: exact or whitespace-tolerant, unique, long enough, inside the guard, non-overlapping', () => {
  const ops = [
    { op: 'heading', find: 'The second thing is the keyboard button', replace: '## The keyboard\n\nThe second thing is the keyboard button' },
    { op: 'paragraph', find: 'every call.\n\nIt is.', replace: 'every call. It is.' },
    { op: 'paragraph', find: 'every   call.\n\nIt is', replace: 'every call. It is' },  // overlaps the merge above
    { op: 'format', find: 'thing', replace: '**thing**' },                              // too short
    { op: 'format', find: 'the menu under my thumb, which', replace: 'the menu under my thumb which never' },  // a structure edit that changes words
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
  assert.equal(S.parseOps('Here you go:\n[{"op":"heading","find":"a","replace":"b"}, {"find":1}, {"op":"x","find":"c","replace":"d"}]').length, 2);
  assert.equal(S.parseOps('no list at all'), null);
  assert.deepEqual(plain(S.parseOps('[]')), []);
});

// Leg 11 (Dan): text that clearly never got refined may be refined as a whole passage. Leg 16 (Dan's ruling [ap:VUAH3Z]):
// a refine is anchored like every op and not word-checked; its guard is the prompt's rules, as for the chunk Refine.
const RAW = 'so um the next thing I want to look at is ap k 8 f s e v which is the engine room map and like the function phone refine in m dot js you know it reads the passage first and then it calls the provider and I mean the cache is read every time so that is fine';
const CLEAN = 'The next thing I want to look at is [ap:K8FSEV], which is the Engine Room map, and the function `phoneRefine` in `m.js`: it reads the passage first, and then it calls the provider.\n\nThe cache is read every time, so that is fine.';
test('the refine op: a clearly unrefined passage (an AP-ID spelled out, a symbol spoken, tics, one big paragraph) is cleaned whole, anchored and not word-checked; the strict guard still holds every other op', () => {
  const draft = DRAFT + '\n\n' + RAW;
  const ok = S.plan(draft, [{ op: 'refine', find: RAW, replace: CLEAN }]);
  assert.deepEqual(plain(ok.edits.map(e => e.op)), ['refine'], 'the cleanup lands');
  assert.ok(S.apply(draft, ok.edits).text.endsWith(CLEAN));
  assert.equal(S.summary(ok.edits), '1 unrefined passage refined');
  assert.deepEqual(plain(S.plan(draft, [{ op: 'format', find: RAW, replace: CLEAN }]).skipped.map(s => s.why)), ['would change words'],
    'the same edit under any other op meets the strict guard');
  assert.deepEqual(plain(S.plan(draft, [{ op: 'refine', find: 'so um the', replace: 'The' }]).skipped.map(s => s.why)), ['anchor too short'], 'an anchor under MIN_FIND_WORDS, as for every op');
  assert.deepEqual(plain(S.plan(draft, [{ op: 'refine', find: RAW.replace('provider', 'model'), replace: CLEAN }]).skipped.map(s => s.why)), ['passage changed'], 'a passage that changed is skipped');
  assert.deepEqual(plain(S.plan(draft, [{ op: 'refine', find: RAW, replace: CLEAN }], draft.length - 40).skipped.map(s => s.why)), ['passage changed'], 'one reaching unsettled text is skipped');
  assert.equal(S.parseOps('[{"op":"refine","find":"a b","replace":"c"}]')[0].op, 'refine', 'parsed as its own kind');
  // STRUCTURE MODE carries Dan's caveat, and the fence lists the op.
  const mode = vm.runInContext('REFINE_STRUCTURE_MODE_PREAMBLE', ctx), fence = vm.runInContext('REFINE_STRUCTURE_FINAL_FENCE', ctx);
  assert.match(mode, /"refine": ONLY for text that, in your best judgment, clearly never got refined at all/);
  assert.match(mode, /Anchor Point IDs spelled out.*\n?.*symbol/s); assert.match(mode, /verbal tics/); assert.match(mode, /no\s+paragraph breaks/);
  assert.match(fence, /"fix", "refine"/);
  // Leg 16: a spelled-out AP-ID or a spoken symbol goes as a refine (which lands), never as a fix (whose 4-word cap drops
  // it); a quoted spelling stays; the prompt no longer says a refine is checked in code.
  assert.match(mode, /still spelled out, or a symbol name still spoken out loud, is never a "fix"/);
  assert.match(mode, /is a "refine" even in otherwise clean text/); assert.match(mode, /quoting the\s+spelling itself as an example/);
  assert.match(mode, /Every edit other than a "fix" or a "refine" is checked in code/); assert.doesNotMatch(mode, /a "refine" for keeping nearly all/);
  assert.match(fence, /always a "refine", never a "fix"/);
});

// Dan's NATO-spelled AP-ID (Leg 13's pair) as the refine edit STRUCTURE MODE now sends it, alone or in a long draft.
const SPOKEN = 'Oops, that was actually Anchor Point Kilo Mike Romeo Alpha Bravo Nine';
const WRITTEN = 'Oops, that was actually [ap:KMRAB9]';
test('a long refine edit and a short whole-draft refine both land (Leg 16: no half-draft cap); Dan\'s spelled AP-ID lands as its handle; every other op keeps the strict guard', () => {
  const draft = DRAFT + '\n\n' + SPOKEN;
  const ok = S.plan(draft, [{ op: 'refine', find: SPOKEN, replace: WRITTEN }]);
  assert.deepEqual(plain(ok.edits.map(e => e.op)), ['refine']);
  assert.ok(S.apply(draft, ok.edits).text.endsWith('\n\n' + WRITTEN), 'the AP-ID lands as its handle, not spelled out');
  // His sentence alone: the whole draft is the refine (the half-draft cap refused this one).
  const alone = S.plan(SPOKEN, [{ op: 'refine', find: SPOKEN, replace: WRITTEN }]);
  assert.deepEqual(plain(alone.edits.map(e => e.op)), ['refine'], 'a short whole-draft refine lands');
  assert.equal(S.apply(SPOKEN, alone.edits).text, WRITTEN);
  // A long unrefined draft, nine tenths of it raw, refined in one edit (the cap refused this one too).
  const longRaw = Array.from({ length: 6 }, () => RAW).join(' and then '), head = '# A short refined start\n\nThis part is refined.\n\n';
  const longClean = Array.from({ length: 6 }, () => CLEAN).join('\n\n');
  const long = S.plan(head + longRaw, [{ op: 'refine', find: longRaw, replace: longClean }]);
  assert.ok(longRaw.length > 0.9 * (head + longRaw).length);
  assert.deepEqual(plain(long.edits.map(e => e.op)), ['refine'], 'a long refine edit lands');
  assert.equal(S.apply(head + longRaw, long.edits).text, head + longClean);
  // Two refine edits together past half the draft land too, beside a heading edit the strict guard passes.
  const two = head + RAW + '\n\n' + RAW.replace('so um', 'and uh');
  const both = S.plan(two, [{ op: 'refine', find: RAW, replace: CLEAN }, { op: 'refine', find: RAW.replace('so um', 'and uh'), replace: CLEAN },
    { op: 'heading', find: 'This part is refined.', replace: '## Refined\n\nThis part is refined.' }]);
  assert.deepEqual(plain(both.edits.map(e => e.op)), ['heading', 'refine', 'refine']);
  // A structure op keeps the strict guard: the same spelled handle as a heading, format, paragraph or emoji edit is refused.
  for (const op of ['heading', 'format', 'paragraph', 'emoji'])
    assert.deepEqual(plain(S.plan(draft, [{ op, find: SPOKEN, replace: WRITTEN }]).skipped.map(s => s.why)), ['would change words'], op);
  assert.equal(S.refineCheck, undefined, 'the refine check is gone');
  for (const name of ['REFINE_KEEP', 'REFINE_NEW', 'REFINE_SHARE', 'REFINE_MIN_WORDS']) assert.equal(S[name], undefined, name + ' is gone');
});

// Leg 17 (Dan's ruling [ap:JBTWWI]): no fix cap; the strict word check only on heading, paragraph, format and emoji edits;
// heading words count toward the anchor minimum.
test('Leg 17: several fixes and a long one land in one pass; structure edits (words locked) and fix or refine edits (words free, unchecked) side by side; a top-heading retitle lands', () => {
  const text = 'We use open code for the agents. The open code service runs in WSL. Restart open code with its script. ' +
    'Open code reads its config at start. Then anchor point uniform papa yankee november seven six documents the phone file.';
  const fixes = [['We use open code for', 'We use OpenCode for'], ['The open code service runs', 'The OpenCode service runs'],
    ['Restart open code with its', 'Restart OpenCode with its'], ['Open code reads its config', 'OpenCode reads its config'],
    ['anchor point uniform papa yankee november seven six documents', '[ap:UPYN76] documents']].map(([find, replace]) => ({ op: 'fix', find, replace }));
  const all = S.plan(text, fixes);
  assert.equal(all.edits.length, 5, 'five fixes in one pass (the cap was three)'); assert.deepEqual(plain(all.skipped), []);
  assert.equal(S.apply(text, all.edits).text, 'We use OpenCode for the agents. The OpenCode service runs in WSL. Restart OpenCode with its script. ' +
    'OpenCode reads its config at start. Then [ap:UPYN76] documents the phone file.', 'the long one (8 words to 1) too');
  // One pass, both kinds: a heading keeps his words (checked), a fix and a refine change them (unchecked); a structure edit
  // that changes words is still refused.
  const draft = DRAFT + '\n\n' + SPOKEN;
  const mixed = S.plan(draft, [
    { op: 'heading', find: 'The second thing is the keyboard button', replace: '## The keyboard\n\nThe second thing is the keyboard button' },
    { op: 'fix', find: 'which must never pick an item by itself', replace: 'which must never, ever pick an item on its own' },
    { op: 'refine', find: SPOKEN, replace: WRITTEN },
    { op: 'format', find: 'whether it is read on every call', replace: 'whether it is **always** read' }]);
  assert.deepEqual(plain(mixed.edits.map(e => e.op)), ['heading', 'fix', 'refine']);
  assert.deepEqual(plain(mixed.skipped.map(s => s.op + ': ' + s.why)), ['format: would change words']);
  assert.equal(S.plan(draft, [{ op: 'fix', find: SPOKEN, replace: WRITTEN }]).edits.length, 1, 'a spelled pair lands as a fix too');
  // A retitle of the top heading, the heading line alone: its words count toward the anchor (it was "anchor too short").
  const titled = '# Dictation by chunks and the cache\n\n' + DRAFT.split('\n').slice(2).join('\n');
  const retitle = S.plan(titled, [{ op: 'heading', find: '# Dictation by chunks and the cache', replace: '# 🎙 The cache, the keyboard and the menu' }]);
  assert.deepEqual(plain(retitle.edits.map(e => e.op)), ['heading']);
  assert.ok(S.apply(titled, retitle.edits).text.startsWith('# 🎙 The cache, the keyboard and the menu\n\n'));
  assert.equal(S.compare('a b c', 'a b d'), 'changed'); assert.equal(S.compare('a b c', '## T\n\na b c'), 'same');
  for (const name of ['FIX_MAX_WORDS', 'MAX_FIXES']) assert.equal(S[name], undefined, name + ' is gone');
});

test('the bar names the headings a pass wrote (Leg 15): by title, on one line, long titles cut, "+N more" past three', () => {
  const e = (op, before, after) => ({ op, before, after });
  assert.equal(S.summary([e('heading', 'The cache is read.', '## Caching\n\nThe cache is read.')]), '1 heading (Caching)');
  assert.equal(S.summary([e('heading', '# Old\n\nText here.', '# New title\n\nText here.'), e('paragraph', 'a\n\nb', 'a b')]), '1 heading (New title) · 1 paragraph break');
  assert.equal(S.summary([e('heading', '## Gone\n\nText.', 'Text.')]), '1 heading', 'a removed heading names nothing');
  const many = ['Caching', 'The keyboard button that stays big when idle', 'Send', 'Undo', 'Two'].map(t => e('heading', 'x', '### **' + t + '**\n\nx'));
  assert.equal(S.summary(many), '5 headings (Caching, The keyboard button that st…, Send, +2 more)');
  assert.equal(S.summary([e('refine', 'raw words here', '## Topic\n\nRaw words here.')]), '1 unrefined passage refined · headings (Topic)', 'a refine that wrote a heading');
  assert.equal(S.summary([e('format', 'the key point', 'the **key point**')]), '1 format', 'no heading, no names');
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
    write: (id, text) => { if (r.failWrite) throw new DOMException('Draft quota exceeded', 'QuotaExceededError'); r.draft = text; log.writes.push(text); },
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

test('Leg 7: a held structure apply that cannot save resolves failed instead of stranding Send forever', async () => {
  const r = rig({ replies: [{ ms: 1000, ops: headingOp }] });
  r.draft = long(6);
  const before = r.draft, final = r.lane.finalPass('d1');
  r.busy = true;
  await r.advance(1200);
  r.failWrite = true; r.busy = false;
  await assert.doesNotReject(r.advance(500));
  assert.equal((await final).outcome, 'failed');
  assert.equal(r.lane.running(), null);
  assert.equal(r.draft, before);
  assert.ok(r.log.notes.some(note => note.includes('Draft quota exceeded')));
});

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
    constructor() { node = this; this.port = { postMessage: msg => {
      if (msg && typeof msg === 'object' && msg.type === 'flush') { const id = msg.id; queueMicrotask(() => this.port.onmessage?.({ data: { type: 'done', id } })); }
    }, onmessage: null }; }
    connect() {} disconnect() {}
  }
  const media = { getUserMedia: async () => { log.gum++; const track = { stop() {}, addEventListener() {} }; return { getTracks: () => [track], getAudioTracks: () => [track] }; } };
  const element = () => ({ dataset: {}, hidden: false, textContent: '', title: '', handlers: {}, setAttribute() {},
    addEventListener(type, fn) { (this.handlers[type] ||= []).push(fn); },
    fire(type) { const e = { type, target: this, pointerId: 1, pointerType: 'touch', clientX: 10, clientY: 10, preventDefault() {} }; for (const fn of this.handlers[type] || []) fn(e); } });
  const dctx = vm.createContext({ performance: { now: () => clock }, document: { hidden: false, addEventListener() {} }, confirm: () => true,
    queueMicrotask, Uint8Array, Int16Array, ArrayBuffer, DataView, addEventListener() {} });
  vm.runInContext(read('dictation.js'), dctx);
  const r = { draft: '', draft2: '', active: 'd1', chunking: 0, log, advance, refineMs };
  const said = [...transcripts], answers = [...passes];
  const wordsOf = id => id === 'd1' ? r.draft : id === 'd2' ? r.draft2 : null, put = (id, text) => { if (id === 'd1') r.draft = text; else if (id === 'd2') r.draft2 = text; };
  r.lane = S.lane({ timers: api, now: () => clock, active: () => r.active, text: wordsOf, busy: () => r.chunking > 0,
    write: put,
    request: (id, text, signal) => {
      log.requests.push({ id, text, at: clock, recording: r.recorder.state() });
      const reply = answers.shift() || { ms: 3000, ops: [] };
      return new Promise((resolve, reject) => {
        api.setTimeout(() => resolve({ text: JSON.stringify(typeof reply.ops === 'function' ? reply.ops(text) : reply.ops) }), reply.ms);
        signal.addEventListener('abort', () => reject(new Error('aborted')));
      });
    },
    applied: (id, info) => log.applied.push({ id, at: clock, recording: r.recorder.state(), final: info.final }), say: () => {} });
  // The wait before a Send, as m.js wires it (sendGate): its bar and its ✕ Cancel send (r.shown), Send through send().
  // The ✕ and the bar follow the pill on screen (boxId, Leg 18).
  r.gate = S.gate({ lane: r.lane, timers: api, now: () => clock, boxId: () => r.active,
    bar: text => { if (text) log.bars.push(text); }, show: p => { r.shown = !!p; r.shownId = p && p.id; }, say: () => {} });
  const sent = id => { log.sends.push({ at: clock, id: id || 'd1', draft: wordsOf(id || 'd1') }); return 'sent'; };
  r.rowSend = () => r.gate.send('d1', sent);  // the row's Send (sendWithStructure)
  r.rowSend2 = () => r.gate.send('d2', sent);
  r.x = () => r.gate.cancel();               // a press on ✕ Cancel send
  async function deliver(text, id) {  // m.js deliverDictated
    r.chunking++;
    try {
      const before = (wordsOf(id) || '').replace(/\s+$/, ''), started = (before ? before + '\n\n' : '') + text;
      put(id, started); log.delivered.push({ id, text, at: clock });
      await later(refineMs);  // the chunk's own Refine (phoneRefine): it applies only to the text it started on
      if (wordsOf(id) !== started) { log.parked.push(text); return 'discarded'; }
      put(id, started.slice(0, started.length - text.length) + refined(text)); return 'applied';
    } finally { r.chunking--; r.lane.landed(id); }
  }
  const button = element(), pause = element(), root = Object.assign(element(), { hidden: true, contains: () => false });
  r.menu = { root, finish: element(), send: element(), cancel: element() };
  r.recorder = dctx.opcDictation.create({ button, pauseButton: pause, deliver, draftId: () => r.active, menu: r.menu,
    finished: id => void r.lane.finalPass(id),                                   // every finish that sends nothing
    send: id => r.gate.dictated(id, () => sent(id)),                            // sendDictated
    pending: (id, on) => r.gate.chunks(id, on, () => r.recorder.cancelSend(id)),  // dictationPending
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

// The standard Refine's exact request (built request and HTTP body), hashed; recorded on main c453bfa0 before Leg 5,
// re-recorded for the deliberate prompt changes since (heading guidance, the emoji grant, the "gonna" and "gotta" spelling fixes).
// Re-recorded for Revision 2 ([ap:0WJZ5O]): request itself is unchanged; /api/note-writer body.user now carries semantic text blocks.
const GOLDEN = { whole: '722ea065dddc03a6', chunk: 'e277ce0104a83e02', reply: '693506249cd339c3', note: 'e6515e122aae9a16', view: '11904e99697bcee3' };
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

// The structure request without `between` (the main box, desktop and /m), hashed; recorded on main 0d56626c (Leg 17's
// STRUCTURE MODE) before Leg 15's `between`; re-recorded for the default system prompt's "gonna" and "gotta" spelling fixes.
const STRUCTURE_GOLDEN = { history: 'b9e1925dcd1d4f06', bare: 'd1dec270f40fa628' };
test('the structure request with a box\'s own context (Leg 15): the turn or the noted item and the chat after it, then STRUCTURE MODE last, all in the cached prefix; without it, byte for byte what it was', () => {
  const turns = ['[USER]\nPlease look at the cache.', '[ASSISTANT]\nThe cache reads 97% from the second call 😀.', '[USER]\nGood; now the structure pass.'];
  let end = 0; const historyBoundaries = turns.map((t, i) => ({ id: 'm' + i, end: end += (i ? 7 : 0) + t.length }));
  const history = turns.join('\n\n---\n\n'), draft = '# Draft\n\nThe draft text, refined.';
  for (const [name, input] of Object.entries({ history: { history, historyBoundaries }, bare: { history: '', historyBoundaries: [] } })) {
    const req = S.request({ core, parts, draft, ...input });
    assert.equal(crypto.createHash('sha256').update(JSON.stringify(req)).digest('hex').slice(0, 16), STRUCTURE_GOLDEN[name], name + ': unchanged without between');
    assert.deepEqual(plain(S.request({ core, parts, draft, ...input, between: [] })), plain(req), name + ': an empty between is none');
  }
  const mode = vm.runInContext('REFINE_STRUCTURE_MODE_PREAMBLE', ctx);
  const reply = core.replyContext({ turn: turns[1], after: turns[2], summary: 'The block he replies to.' });
  const note = core.noteContext({ item: turns[1], after: turns[2], kind: 'item' });
  const cases = {
    // Reply-to's adapter: THE TURN and CHAT AFTER IT; REPLY MODE (its last block, how to clean the text) left out.
    reply: { between: reply.between.slice(0, -1), has: ['THE TURN BEING REPLIED TO', 'CHAT AFTER THE TURN'], not: ['REPLY MODE', 'The block he replies to.'] },
    // The note editor's: THE NOTED ITEM, CHAT AFTER IT and NOTE MODE (its heading guidance for notes is a structure rule).
    note: { between: note.between, has: ['THE NOTED ITEM', 'CHAT AFTER THE NOTED ITEM', 'NOTE MODE', 'HEADINGS IN A NOTE'], not: [] },
    // A string block works too.
    text: { between: ['===== A BLOCK OF ITS OWN =====\nRead-only.'], has: ['A BLOCK OF ITS OWN'], not: [] },
  };
  for (const [name, { between, has, not }] of Object.entries(cases)) {
    const req = S.request({ core, parts, history, historyBoundaries, draft, between });
    const texts = between.map(b => typeof b === 'string' ? b : b.text);
    assert.deepEqual(plain(req.between), [...texts, mode], name + ': its own blocks in order, then STRUCTURE MODE last');
    const marks = req.anthropicUser.flatMap((b, i) => b.cache_control ? [i] : []);
    assert.equal(marks.length, 1, name + ': one breakpoint');
    const head = req.anthropicUser.slice(0, marks[0] + 1).map(b => b.text).join('');
    assert.ok(head.includes('The cache reads 97%') && head.endsWith(mode), name + ': the history, its blocks and STRUCTURE MODE cached');
    for (const text of has) assert.ok(head.includes(text), name + ': ' + text + ' in the cached prefix');
    for (const text of not) assert.ok(!req.user.includes(text), name + ': ' + text + ' left out');
    assert.ok(req.user.indexOf(mode) > Math.max(...texts.map(t => req.user.indexOf(t))), name + ': STRUCTURE MODE after them');
    assert.ok(!head.includes('The draft text, refined.') && req.user.includes('<draft>\n' + draft + '\n</draft>'), name + ': the draft after the cached prefix');
    assert.ok(req.user.endsWith(vm.runInContext('REFINE_STRUCTURE_FINAL_FENCE', ctx)), name + ': the structure fence last');
    assert.equal(req.system, parts.system);
  }
  // A View note's: no conversation, NOTE MODE alone before STRUCTURE MODE, still one cached prefix with the system prompt.
  const view = S.request({ core, parts, history: '', historyBoundaries: [], draft: 'A View note.', between: core.noteContext({ item: '', after: '', kind: 'session' }).between });
  assert.equal(view.anthropicUser.filter(b => b.cache_control).length, 1);
  assert.ok(view.anthropicUser[0].text.startsWith('===== NOTE MODE') && view.anthropicUser[0].text.endsWith(mode));
});

test('Leg 18 · ＋ while a turn finishes: the next recording starts at once, and the old turn still sends exactly itself — refined, one final pass, once — while the new one records', async () => {
  const first = long(4) + ' um', second = long(3) + ' um', turn2 = long(2) + ' um';
  const r = recordingRig({ refineMs: 400, transcripts: [{ text: first, ms: 500 }, { text: second, ms: 500 }, { text: turn2, ms: 400 }],
    passes: [{ ms: 700, ops: headingOp }] });
  await r.tap(); r.talk(4); await r.advance(500);
  await r.side(); r.talk(3);                                  // ⏎: chunk 1; the last chunk records
  await r.tap(); await r.side();                                             // 📤: A's Finish and send
  assert.equal(r.recorder.state(), 'finishing');
  r.active = 'd2';                                            // ＋: the box moves to the fresh pill
  await r.tap();                                              // 🎙 starts the next turn at once
  assert.equal(r.recorder.state(), 'recording');
  r.talk(2); await r.side();                                  // B records and submits a chunk while A still transcribes
  assert.equal(r.draft2, '', 'B\'s chunk is on its way, not in the draft yet');
  await r.advance(8000);                                      // A drains, its final pass runs, it sends — while B is paused
  assert.deepEqual(r.log.sends.map(s => s.id), ['d1'], 'A sent once, by its own id');
  assert.equal(r.log.sends[0].draft, '## Topic\n\n' + refined(first) + '\n\n' + refined(second),
    'A sent exactly A\'s text: both chunks refined, one final pass');
  assert.equal(r.log.requests.filter(q => q.id === 'd1').length, 1, 'A\'s final pass ran once');
  assert.equal(r.draft2, refined(turn2), 'B\'s chunk landed refined in B alone, in order');
  assert.equal(r.recorder.state(), 'recording', 'B was never disturbed');
  r.talk(1); await r.tap(); await r.side(); await r.advance(6000);           // B finishes and sends on its own draft
  assert.deepEqual(r.log.sends.map(s => s.id), ['d1', 'd2'], 'each turn sent exactly once');
  assert.equal(r.log.requests.filter(q => q.id === 'd2').length, 1, 'B\'s final pass ran once');
});

test('Leg 18 · ✕ on the old turn while the new one records cancels only the old: nothing sent, its chunks and pass still land, the recording undisturbed', async () => {
  const first = long(4) + ' um', second = long(3) + ' um', turn2 = long(2) + ' um';
  const r = recordingRig({ refineMs: 400, transcripts: [{ text: first, ms: 500 }, { text: second, ms: 500 }, { text: turn2, ms: 400 }],
    passes: [{ ms: 500, ops: headingOp }] });
  await r.tap(); r.talk(4); await r.advance(500);
  await r.side(); r.talk(3); await r.tap(); await r.side();
  r.active = 'd2'; await r.tap(); r.talk(2);                  // B records while A drains
  r.active = 'd1';                                            // Dan taps back on A's busy pill: the ✕ is A's again
  assert.equal(r.shownId, 'd1');
  await r.advance(600);                                       // past ✕'s 500 ms guard
  assert.equal(r.x(), true);                                  // ✕ cancels A's waiting Send
  await r.advance(8000);
  assert.deepEqual(r.log.sends, [], 'nothing was sent');
  assert.equal(r.draft, '## Topic\n\n' + refined(first) + '\n\n' + refined(second), 'A\'s chunks landed refined and its pass still landed');
  assert.equal(r.recorder.state(), 'recording', 'B\'s recording undisturbed');
  r.active = 'd2'; r.talk(1); await r.tap(); await r.side(); await r.advance(6000);
  assert.deepEqual(r.log.sends.map(s => s.id), ['d2'], 'B sends once on its own');
});

test('Leg 18 · two waiting sends at once: each keeps its own wait, the ✕ follows the pill on screen, and neither loses, crosses or double-sends', async () => {
  const first = long(4) + ' um', turn2 = long(3) + ' um';
  const r = recordingRig({ refineMs: 300, transcripts: [{ text: first, ms: 300 }, { text: turn2, ms: 300 }],
    passes: [{ ms: 1200, ops: headingOp }, { ms: 600, ops: [] }] });
  await r.tap(); r.talk(4); await r.advance(400); await r.tap(); await r.side();       // A finishes: its pass and Send wait
  r.active = 'd2'; await r.tap(); r.talk(3); await r.advance(400); await r.tap(); await r.side();  // B finishes while A waits
  await r.advance(300);
  assert.equal(r.shownId, 'd2', 'the ✕ follows the box: B\'s pill is on screen');
  await r.advance(600);
  assert.equal(r.x(), true);                                            // ✕ cancels B (the box's own wait)
  await r.advance(6000);
  assert.deepEqual(r.log.sends.map(s => s.id), ['d1'], 'A alone sent, exactly once, its own text');
  assert.equal(r.log.sends[0].draft, '## Topic\n\n' + refined(first));
  assert.equal(r.draft2, refined(turn2), 'B kept its words: cancelled, not sent');
  // The same again without the cancel: both send, each once, in their own order.
  const q = recordingRig({ refineMs: 300, transcripts: [{ text: first, ms: 300 }, { text: turn2, ms: 300 }],
    passes: [{ ms: 900, ops: headingOp }, { ms: 500, ops: [] }] });
  await q.tap(); q.talk(4); await q.advance(400); await q.tap(); await q.side();
  q.active = 'd2'; await q.tap(); q.talk(3); await q.advance(400); await q.tap(); await q.side();
  await q.advance(8000);
  assert.deepEqual(q.log.sends.map(s => s.id), ['d1', 'd2'], 'both turns sent, each exactly once');
  assert.equal(q.log.sends[1].draft, refined(turn2));
});

test('a queued final pass retains its own opaque request context across another pass',async()=>{
  const timers={setTimeout:()=>0,clearTimeout(){},setInterval:()=>0,clearInterval(){}},calls=[];
  let release;
  const lane=S.lane({timers,active:()=>null,text:()=> 'A whole draft with enough words.',busy:()=>false,write(){},
    request:(id,text,signal,binding)=>{calls.push({id,binding});return id==='first'?new Promise(done=>release=()=>done({text:'[]'})):Promise.resolve({text:'[]'});}});
  const first=lane.finalPass('first',{manager:'First Manager'}),binding={manager:'Captured Manager'};
  const second=lane.finalPass('second',binding);
  await settle();assert.equal(calls.length,1);release();await first;await second;
  assert.equal(calls[1].id,'second');assert.equal(calls[1].binding,binding);
});
test('the dictated gate waits on the supplied final pass without starting another one',async()=>{
  const timers={setTimeout:()=>0,clearTimeout(){},setInterval:()=>0,clearInterval(){}};
  let release,started=0,sent=0;
  const pass=new Promise(done=>release=done),lane={finalPass:()=>{started++;return Promise.resolve();},estimate:()=>8000,forget(){},hold:()=>null};
  const gate=S.gate({lane,timers}),waiting=gate.dictated('draft',()=>{sent++;},pass);
  assert.equal(started,0);assert.equal(sent,0);release();await waiting;assert.equal(sent,1);
});
