// Reply agent emoji feedback in the One-Pass Block Planner: the planner returns a machine-only
// feedback object ({ request, answer }) beside its line-range blocks. assemble verifies the exact
// request witness and the emoji-only answer, protects a trailing source emoji line and the
// request line from omit, and emits one __feedback__ words pill (selected by default). The
// one-pass Reply plan/Send path carries the assembled pills through buildReplySubmission. The
// prompt tests use the real Block Planner buildRequest and Reply Refine/structure composition
// (REPLY_MODE_SPEAKING, REPLY_EMOJI_GRANT, BLOCK_PLANNER_REPLY_ADDITION, BLOCK_PLANNER_NOTE_ADDITION).
// No production function is replaced, and every emoji below is mocked model output.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { page, settle } = require('./dictation-scopes-fixture.cjs');

const REQUEST = 'Give me an emoji score for that answer, Reply agent, one to eight.';
const SOURCE = 'The retry fix looks right. ' + REQUEST;

// One real page context for the pure assemble/buildRequest tests; assemble is pure and state-free.
const plannerCtx = page().ctx;
const P = plannerCtx.opcBlockPlanner;
const plain = value => JSON.parse(JSON.stringify(value));
const systemText = value => typeof value === 'string' ? value : JSON.stringify(value ?? '');
const transcription = text => text.match(/<transcription>\n([\s\S]*?)\n<\/transcription>/)?.[1] || '';
const input = (f, text) => { const box = f.q('textarea'); box.value = text; box.fire('input'); };
const turn = f => { const key = 'item:claude:sess1@replyEmoji'; f.ctx.opcReply.open({ star: { key }, who: 'assistant', text: 'Ship the retry fix.' }); return key; };
const plan = (blocks, feedback = null, omit = []) => JSON.stringify({ blocks, omit, feedback });
const wordsBlock = (ranges = [[1, 1]], heading = 'His words') => ({ id: 'b1', kind: 'words', heading, summary: '', ranges, glue: [] });
const relatedBlock = (summary, range = [1, 1], id = 'b1', heading = 'Retry fix') => ({ id, kind: 'related', heading, summary, ranges: [range], glue: [] });
const assemble = (snapshot, rawPlan, opts = {}) => plain(P.assemble(snapshot, typeof rawPlan === 'string' ? rawPlan : JSON.stringify(rawPlan), null, { surface: 'reply', ...opts }));
const feedbackBlocks = out => out.plan.blocks.filter(b => b.isFeedback);
const sourceText = out => out.plan.blocks.filter(b => !b.isFeedback).map(b => b.danText).join('\n\n');
const numberedLines = said => {
  const m = said.match(/<numbered-draft>\n([\s\S]*?)\n<\/numbered-draft>/);
  return m ? m[1].split('\n').length : 1;
};

test('emojiLine accepts one emoji-only line and rejects prose, plain numbers and multi-line values', () => {
  for (const good of ['8️⃣', '1️⃣', '👍', '👍🔥', '#️⃣']) assert.equal(P.emojiLine(good), good);
  assert.equal(P.emojiLine('  👍  '), '👍');
  for (const bad of ['', 'eight out of eight', '👍 but only just', '👍\n👍', '8', 8, null, undefined, 'abc']) {
    assert.equal(P.emojiLine(bad), '', `emojiLine should reject ${JSON.stringify(bad)}`);
  }
});

test('valid feedback is a separate selected words pill, never a snapshot quotation', () => {
  const out = assemble(SOURCE, plan([relatedBlock('You proposed the retry fix.', [1, 1])], { request: REQUEST, answer: '8️⃣' }));
  assert.equal(out.ok, true);
  assert.equal(out.plan.blocks.length, 2);
  assert.equal(out.plan.blocks[0].danText, SOURCE);
  assert.deepEqual(out.plan.blocks[1], {
    id: '__feedback__', kind: 'words', heading: 'Reply agent feedback', summary: '', danText: '8️⃣',
    ranges: [], glueApplied: 0, glueSkipped: [], keptSummary: false, isFeedback: true,
  });
  assert.equal(out.selectedById.__feedback__, true, 'the feedback pill is selected by default');
  assert.ok(!SOURCE.includes('8️⃣'), 'the supplied answer is not a source quotation');
});

for (const [label, answer] of [['keycap eight', '8️⃣'], ['keycap one', '1️⃣'], ['ordinary thumbs-up', '👍'], ['two emojis', '👍🔥']]) {
  test('feedback accepts a supplied emoji-only answer: ' + label, () => {
    const out = assemble(REQUEST, plan([wordsBlock()], { request: REQUEST, answer }));
    const own = feedbackBlocks(out);
    assert.equal(own.length, 1);
    assert.equal(own[0].danText, answer);
    assert.equal(sourceText(out), REQUEST);
  });
}

test('a raw plan that repeats the feedback key still yields at most one supplied answer', () => {
  const raw = '{"blocks":[' + JSON.stringify(wordsBlock()) + '],"omit":[],"feedback":' +
    JSON.stringify({ request: REQUEST, answer: '8️⃣' }) + ',"feedback":' + JSON.stringify({ request: REQUEST, answer: '7️⃣' }) + '}';
  const out = plain(P.assemble(REQUEST, raw, null, { surface: 'reply' }));
  const own = feedbackBlocks(out);
  assert.equal(own.length, 1, 'more than one supplied answer reached the blocks');
  assert.equal(own[0].danText, '7️⃣');
  assert.equal(sourceText(out), REQUEST);
});

const MALFORMED = [
  ['not an object', 'not JSON at all'],
  ['an array', [{ request: REQUEST, answer: '8️⃣' }]],
  ['missing answer', { request: REQUEST }],
  ['empty answer', { request: REQUEST, answer: '' }],
  ['prose answer', { request: REQUEST, answer: 'eight out of eight' }],
  ['emoji with words', { request: REQUEST, answer: '👍 but only just' }],
  ['two answer lines', { request: REQUEST, answer: '👍\n👍' }],
  ['number answer', { request: REQUEST, answer: 8 }],
  ['missing request', { answer: '8️⃣' }],
  ['empty request', { request: '', answer: '8️⃣' }],
  ['whitespace request', { request: '   ', answer: '8️⃣' }],
  ['unknown request witness', { request: 'Please rate this answer with one emoji.', answer: '8️⃣' }],
];
for (const [label, feedback] of MALFORMED) {
  test('malformed or unwitnessed feedback adds no answer and keeps the source: ' + label, () => {
    const out = assemble(REQUEST, plan([wordsBlock()], feedback));
    assert.equal(feedbackBlocks(out).length, 0);
    assert.equal(out.plan.blocks.length, 1, 'the unusable feedback left a pill of its own');
    assert.equal(out.plan.blocks[0].kind, 'words');
    assert.equal(out.plan.blocks[0].danText, REQUEST);
    assert.ok(!JSON.stringify(out.plan.blocks).includes('8️⃣'), 'an invalid supplied answer reached a block');
  });
}

for (const [label, feedback, expected] of [
  ['an extra field', { request: REQUEST, answer: '8️⃣', prose: 'An invented paragraph.' }, '8️⃣'],
  ['prose appended after the answer', { request: REQUEST, answer: '8️⃣\n\nAn invented paragraph.' }, null],
]) {
  test('invented prose in feedback cannot reach the message: ' + label, () => {
    const out = assemble(REQUEST, plan([wordsBlock()], feedback));
    assert.ok(!JSON.stringify(out.plan.blocks).includes('An invented paragraph'), 'the invented prose reached a block');
    const own = feedbackBlocks(out);
    if (expected) {
      assert.equal(own.length, 1);
      assert.equal(own[0].danText, expected);
    } else {
      assert.equal(own.length, 0);
    }
    assert.equal(sourceText(out), REQUEST);
  });
}

test('the exact request witness survives when the model lists it as a removed direction, and block claims win', () => {
  const snapshot = 'Meta line.\n\n' + REQUEST; // lines 1, 3; line 2 blank
  const out = assemble(snapshot, plan([wordsBlock([[1, 1]])], { request: REQUEST, answer: '👍' }, [[3, 3]]));
  const own = feedbackBlocks(out);
  assert.equal(own.length, 1);
  assert.equal(own[0].danText, '👍');
  assert.equal(sourceText(out), snapshot, 'the request witness was removed from his words');
  assert.deepEqual(plain(out.plan.omittedRanges), [], 'the protected request line was omitted');

  const claimed = assemble(snapshot, plan([wordsBlock([[1, 3]])], { request: REQUEST, answer: '👍' }, [[3, 3]]));
  assert.deepEqual(plain(claimed.plan.omittedRanges), []);
  assert.equal(claimed.plan.blocks[0].danText, snapshot);
  assert.equal(feedbackBlocks(claimed).length, 1);
});

test('a trailing source emoji line survives a conflicting removal and suppresses a generated answer', () => {
  const snapshot = REQUEST + '\n\n8️⃣'; // lines 1, 3; line 2 blank
  const out = assemble(snapshot, plan([wordsBlock([[1, 1]])], { request: REQUEST, answer: '7️⃣' }, [[3, 3]]));
  assert.equal(out.ok, true);
  assert.equal(feedbackBlocks(out).length, 0, 'a second generated feedback line was added');
  assert.equal(sourceText(out), snapshot, 'the trailing source emoji was removed');
  assert.ok(!JSON.stringify(out.plan.blocks).includes('7️⃣'), 'the suppressed supplied answer reached the blocks');
  assert.equal((sourceText(out).match(/8️⃣/g) || []).length, 1);
  assert.deepEqual(plain(out.plan.omittedRanges), [], 'the trailing emoji line was omitted');
});

test('exact source order and unrelated content survive alongside feedback', () => {
  const unrelated = 'Unrelated: water the garden before Friday.';
  const snapshot = 'Topic one: ship the retry fix.\n\n' + unrelated + '\n\n' + REQUEST;
  const out = assemble(snapshot, plan([
    relatedBlock('You proposed shipping the retry fix.', [1, 1], 'b1', 'Retry fix'),
    { id: 'b2', kind: 'words', heading: 'Garden', summary: '', ranges: [[3, 3]], glue: [] },
  ], { request: REQUEST, answer: '👍' }));
  assert.equal(out.ok, true);
  const own = feedbackBlocks(out);
  assert.equal(own.length, 1);
  assert.equal(own[0].danText, '👍');
  assert.equal(sourceText(out), snapshot, 'his unrelated words and their order were not preserved exactly');
  assert.equal(out.plan.blocks[0].danText, 'Topic one: ship the retry fix.');
  assert.equal(out.plan.blocks[1].danText, unrelated);
  assert.equal(out.plan.blocks[2].id, '__unplaced__');
  assert.equal(out.plan.blocks[2].danText, REQUEST);
  assert.equal(out.plan.blocks[3].id, '__feedback__');
});

for (const [form, source] of [
  ['role, the block planner', 'Block planner, give me one emoji for that answer.'],
  ['name, Refine agent', 'Refine agent, answer with one emoji rating for that answer.'],
  ['name, Reply agent', 'Reply agent, give me one emoji score for that answer.'],
]) {
  test('an explicit request addressed by ' + form + ' is admitted', () => {
    const out = assemble(source, plan([relatedBlock('Feedback ask.', [1, 1], 'b1', 'Feedback ask')], { request: source, answer: '👍' }));
    const own = feedbackBlocks(out);
    assert.equal(own.length, 1);
    assert.equal(own[0].danText, '👍');
    assert.equal(sourceText(out), source);
  });
}

test('model prose never becomes Dan words: a words-block summary is dropped and a related summary stays in the quotation only', () => {
  const request = 'Give me one emoji, Reply agent.';
  const source = 'The retry fix looks right. ' + request;
  const alone = assemble(source, plan([{ id: 'b1', kind: 'words', heading: 'Words', summary: 'An invented paraphrase of his words.', ranges: [[1, 1]], glue: [] }]));
  assert.equal(alone.plan.blocks[0].summary, '', 'a words-only block never carries a summary');
  assert.equal(alone.plan.blocks[0].danText, source);
  assert.ok(!JSON.stringify(alone.plan.blocks).includes('An invented paraphrase'));

  const mixed = assemble(source, plan([relatedBlock('An earlier-turn summary, not his words.', [1, 1])], { request, answer: '👍' }));
  assert.equal(mixed.plan.blocks[0].danText, source, 'Dan words still come from the snapshot only');
  assert.equal(mixed.plan.blocks[0].summary, 'An earlier-turn summary, not his words.');
  const sub = plain(P.buildReplySubmission({
    plan: mixed.plan,
    selectedById: mixed.selectedById,
    replyDescriptor: { key: 'item:claude:sess1@replyEmoji' },
    formatSection: (r, pill) => 'QUOTE:' + pill.summary + '|' + pill.text,
  }));
  const quote = sub.replySegments.find(s => s.kind === 'quote');
  const dans = sub.replySegments.filter(s => s.kind === 'dan').map(s => s.text);
  assert.ok(quote.text.includes('An earlier-turn summary, not his words.'));
  assert.deepEqual(dans, [source, '👍']);
  assert.ok(dans.every(text => !text.includes('earlier-turn summary')), 'summary prose leaked into a dan segment');
});

test('the Note surface ignores feedback and never emits an emoji feedback pill', () => {
  const out = assemble(REQUEST, plan([wordsBlock()], { request: REQUEST, answer: '👍' }), { surface: 'note' });
  assert.equal(out.ok, true);
  assert.equal(feedbackBlocks(out).length, 0);
  assert.equal(out.plan.blocks.length, 1);
  assert.equal(out.plan.blocks[0].danText, REQUEST);
});

test('one-pass Reply plan checks the feedback pill by default, keeps it in the saved plan, and Send carries it once unchanged', async () => {
  const f = page({ planText: plan([relatedBlock('You proposed the retry fix.', [1, 1], 'b1', 'Retry fix')], { request: REQUEST, answer: '8️⃣' }) });
  const key = turn(f);
  input(f, SOURCE);
  await f.advance(1600); await settle(120);
  assert.equal(f.state.plans.length, 1, 'typing idle ran one plan');
  const r = f.ctx.opcReply.reply(key);
  assert.equal(r.plan.blocks.length, 2);
  const own = r.plan.blocks[1];
  assert.equal(own.id, '__feedback__');
  assert.equal(own.kind, 'words');
  assert.equal(own.isFeedback, true);
  assert.equal(own.danText, '8️⃣');
  assert.equal(r.selectedById.__feedback__, true, 'the feedback pill is selected by default');
  assert.equal(r.selectedById.b1, true);
  assert.equal(f.q('.opc-note-save').textContent, 'Send · 2');
  assert.equal(f.q('.opc-plan-pills').children.filter(chip => chip.dataset.blockId === '__feedback__').length, 1);

  const saved = JSON.parse(f.ctx.localStorage.getItem('pane_composer_v1')).snapshot.pills.find(p => p.box === r.box);
  assert.equal(saved.meta.plan.blocks.find(b => b.isFeedback).danText, '8️⃣');
  assert.equal(saved.meta.selectedById.__feedback__, true);

  f.ctx.opcReply.close();
  assert.equal(f.ctx.opcReply.open({ star: { key }, who: 'assistant', text: 'Ship the retry fix.' }), true);
  const again = f.ctx.opcReply.reply(key);
  assert.equal(again.plan.blocks.find(b => b.isFeedback).danText, '8️⃣', 'a fresh read dropped the supplied answer');
  assert.equal(again.plan.blocks.find(b => b.isFeedback).kind, 'words', 'a fresh read dropped the kind');
  assert.equal(again.selectedById.__feedback__, true);

  const callsBefore = f.state.plans.length + f.bodies('structure').length + f.bodies('refine').length;
  f.q('.opc-note-save').click(); await settle(120);
  assert.equal(f.state.sends.length, 1);
  const sections = f.state.sends[0].split('\n\n---\n\n');
  assert.equal(sections.length, 2);
  assert.ok(sections[0].endsWith(SOURCE));
  assert.equal(sections[1], '8️⃣', 'the supplied answer is not its own unchanged words-only section');
  assert.equal((f.state.sends[0].match(/8️⃣/g) || []).length, 1);
  assert.equal(f.state.plans.length + f.bodies('structure').length + f.bodies('refine').length, callsBefore,
    'clean Send made zero extra LLM calls');
  assert.equal(f.ctx.opcReply.waiting(key), false);
});

test('a snapshot that already ends with a cleanup-produced emoji line suppresses a conflicting planner answer and sends once', async () => {
  const source = 'The retry fix looks right. Give me an emoji score, Reply agent, one to eight.';
  const request = 'Give me an emoji score, Reply agent, one to eight.';
  const clean = source + '\n\n8️⃣';
  const f = page({
    refineText: raw => transcription(raw) + '\n\n8️⃣',
    planText: plan([wordsBlock([[1, 3]])], { request, answer: '7️⃣' }),
  });
  const key = turn(f);
  input(f, source);
  const c = f.ctx.opcComposer.get(), box = 'reply:' + key, pillId = c.state().shown[box];
  c.refine(pillId, { selectionStart: 0, selectionEnd: source.length });
  await settle(160);
  const r = f.ctx.opcReply.reply(key);
  assert.equal(r.pill.text, clean, 'the cleanup answer landed on one final line');
  assert.equal(f.bodies('refine').length, 1);
  assert.equal(f.state.plans.length, 1, 'autoPlan planned the cleaned snapshot');
  assert.equal(r.plan.blocks.some(b => b.isFeedback), false, 'the existing emoji line suppresses a generated answer');
  assert.ok(!JSON.stringify(r.plan.blocks).includes('7️⃣'));

  f.q('.opc-note-save').click(); await settle(120);
  assert.equal(f.state.sends.length, 1);
  assert.equal(f.state.sends[0], clean, 'the cleaned source went out as his one words section');
  assert.equal((f.state.sends[0].match(/8️⃣/g) || []).length, 1, 'the cleanup answer was duplicated');
  assert.ok(!f.state.sends[0].includes('7️⃣'), 'a second supplied answer was added beside the cleanup answer');
  assert.ok(!f.state.sends[0].includes('Reply agent feedback'));
});

test('prompt: the Reply planner carries BLOCK_PLANNER_REPLY_ADDITION with the feedback rules and JSON shape', () => {
  const ctx = plannerCtx;
  const req = ctx.opcBlockPlanner.buildRequest({
    core: ctx.opcRefineCore, surface: 'reply',
    turn: { kind: 'assistant', item: 'Ship the retry fix.', history: '', after: '' }, draft: REQUEST,
  });
  assert.ok(req.system.includes(vm.runInContext('BLOCK_PLANNER_SYSTEM_PROMPT', ctx)));
  assert.ok(req.system.includes(vm.runInContext('BLOCK_PLANNER_REPLY_ADDITION', ctx)));
  assert.match(req.system, /SURFACE: REPLY TO AN EARLIER TURN/);
  assert.match(req.system, /EXPLICIT EMOJI FEEDBACK IN REPLY/);
  assert.match(req.system, /"feedback"/);
  assert.match(req.system, /"request"/);
  assert.match(req.system, /"answer"/);
  assert.match(req.system, /emoji/i);
  assert.match(req.system, /prose/i, 'the planner rules lost the no-prose answer limit');
  assert.match(req.system, /already[\s\S]{0,220}emoji|emoji[\s\S]{0,220}already/i, 'the planner rules lost the "already has an emoji answer" limit');
  assert.match(req.system, /(?:feedback[\s\S]{0,400}(?:Reply agent|block writer|block planner|Refine agent)|(?:Reply agent|block writer|block planner|Refine agent)[\s\S]{0,400}feedback)/i,
    'the routing rule does not name the Reply agents that may receive the request');
  assert.doesNotMatch(req.system, /CHAT-TURN NOTE/);
  assert.match(req.user, /<numbered-draft>\n1 \| /);
});

test('prompt: the Note planner uses BLOCK_PLANNER_NOTE_ADDITION and always forbids feedback', () => {
  const ctx = plannerCtx;
  const req = ctx.opcBlockPlanner.buildRequest({
    core: ctx.opcRefineCore, surface: 'note',
    turn: { kind: 'assistant', item: 'Note item.', history: '', after: '' }, draft: 'My note.',
  });
  assert.ok(req.system.includes(vm.runInContext('BLOCK_PLANNER_NOTE_ADDITION', ctx)));
  assert.match(req.system, /Always set "feedback": null \(emoji feedback is Reply-only\)/);
  assert.doesNotMatch(req.system, /EXPLICIT EMOJI FEEDBACK IN REPLY/);
  assert.doesNotMatch(req.system, /Reply agent feedback/);
});

test('prompt: the Reply speaking-box Refine context grants emoji feedback to either Reply agent', async () => {
  const f = page(), key = turn(f);
  input(f, 'Reply agent, give me one emoji for that answer.');
  const c = f.ctx.opcComposer.get(), box = 'reply:' + key;
  c.refine(c.state().shown[box]);
  await settle(160);
  const body = f.bodies('refine')[0];
  assert.ok(body, 'no Reply Refine request was made');
  const all = body.text + '\n' + systemText(body.body.system);
  assert.match(all, /REPLY MODE/);
  assert.match(all, /EXPLICIT EMOJI FEEDBACK IN REPLY/);
  assert.match(all, /emoji/i);
  assert.match(all, /(?:feedback[\s\S]{0,400}(?:Reply agent|block writer|Refine agent|block planner)|(?:Reply agent|block writer|Refine agent|block planner)[\s\S]{0,400}feedback)/i,
    'the routing rule does not name the Reply agents that may receive the request');
  assert.ok(body.text.includes(vm.runInContext('REPLY_MODE_SPEAKING', f.ctx)));
  assert.ok(body.body.system.includes(vm.runInContext('REPLY_EMOJI_GRANT', f.ctx)));
});

test('prompt: the Reply structure pass shares the same REPLY_EMOJI_GRANT system prefix', async () => {
  const f = page(), key = turn(f);
  input(f, 'Reply agent, give me one emoji for that answer.');
  await f.advance(1600); await settle(120);
  const body = f.bodies('structure')[0];
  assert.ok(body, 'no Reply structure request was made');
  assert.match(body.text, /STRUCTURE MODE/);
  assert.ok(body.body.system.includes(vm.runInContext('REPLY_EMOJI_GRANT', f.ctx)));
  assert.match(body.body.system, /EXPLICIT EMOJI FEEDBACK IN REPLY/);
});

test('selection Refine keeps the surrounding source and carries only the supplied emoji result', async () => {
  const request = 'Block writer, give your rating as one emoji.';
  const before = 'Keep this prefix.\n\n', after = '\n\nKeep this suffix.';
  const source = before + request + after;
  const f = page({ refineText: raw => transcription(raw) + '\n\n8️⃣' });
  const key = turn(f); input(f, source);
  const c = f.ctx.opcComposer.get(), box = 'reply:' + key, pillId = c.state().shown[box];
  c.refine(pillId, { selectionStart: before.length, selectionEnd: before.length + request.length });
  await settle(160);
  const body = f.bodies('refine')[0];
  assert.equal(transcription(body.text), request);
  assert.match(body.text, /<draft-before>\nKeep this prefix/);
  assert.match(body.text, /<draft-after>[\s\S]*Keep this suffix/);
  assert.match(systemText(body.body.system), /EXPLICIT EMOJI FEEDBACK IN REPLY/);
  assert.equal(f.ctx.opcReply.reply(key).pill.text, before + request + '\n\n8️⃣' + after);
});

for (const [label, block] of [
  ['a related pill', relatedBlock('You proposed the retry fix.', [1, 1], 'b1', 'The retry fix')],
  ['a words-only pill', wordsBlock([[1, 1]])],
]) {
  test('prompt: ' + label + ' Refine context grants the same emoji-feedback routing rule', async () => {
    const source = 'The retry fix looks right.';
    const f = page({ planText: plan([block]) });
    const key = turn(f);
    input(f, source);
    await f.advance(1600); await settle(120);
    assert.equal(f.state.plans.length, 1);
    const r = f.ctx.opcReply.reply(key);
    assert.equal(r.plan.blocks.length, 1);
    const c = f.ctx.opcComposer.get();
    c.refine(c.state().shown[r.box]);
    await settle(160);
    const body = f.bodies('refine').at(-1);
    assert.ok(body, 'no Refine request was made');
    const all = body.text + '\n' + systemText(body.body.system);
    assert.match(all, /<replied-turn>/);
    assert.match(all, /EXPLICIT EMOJI FEEDBACK IN REPLY/);
    assert.match(all, /(?:feedback[\s\S]{0,400}(?:Reply agent|block writer|Refine agent|block planner)|(?:Reply agent|block writer|Refine agent|block planner)[\s\S]{0,400}feedback)/i);
  });
}

test('prompt: Note and main Refine scopes do not gain the Reply feedback routing', async () => {
  const f = page();
  assert.equal(f.ctx.opcNoteEditor.open({ title: 'Note', key: 'item:claude:sess1@noteEmoji', text: '', context: { item: 'item:claude:sess1@noteEmoji' },
    message: { text: 'The message.' }, save: async () => ({ ok: true }) }), true);
  const box = f.q('textarea');
  box.value = 'A note about the retry fix.';
  box.fire('input');
  box.setSelectionRange(0, box.value.length);
  f.document.activeElement = box;
  const c = f.ctx.opcComposer.get(), boxId = 'note:item:claude:sess1@noteEmoji';
  c.refine(c.state().shown[boxId], { selectionStart: 0, selectionEnd: box.value.length });
  await settle(160);
  const note = f.bodies('refine').at(-1);
  assert.ok(note, 'no Note Refine request was made');
  assert.match(note.text, /NOTE MODE/);
  const all = note.text + '\n' + systemText(note.body.system);
  assert.doesNotMatch(all, /EXPLICIT EMOJI FEEDBACK IN REPLY/);
  assert.doesNotMatch(all, /feedback/i, 'the Reply feedback routing leaked into NOTE MODE');
  const main = vm.runInContext('String(REFINE_DEFAULT_SYSTEM_PROMPT)', f.ctx);
  assert.doesNotMatch(main, /EXPLICIT EMOJI FEEDBACK IN REPLY|Reply agent feedback/i);
  assert.doesNotMatch(main, /feedback/i, 'the Reply feedback routing leaked into the main Refine scope');
});
