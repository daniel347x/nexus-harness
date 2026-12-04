// Reply agent emoji feedback (bounded repair): the writer's machine-only feedback carrier is not an ordinary draft
// quotation. The writer supplies the answer; these tests never invent a rating, and every emoji below is a mocked
// model output. The behavioral tests use the real writerBlocks, the real Reply view's selection, storage and Send, and
// the exposed RA&B chain; the prompt tests use the real request composition. No production function is replaced.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { page, settle } = require('./dictation-scopes-fixture.cjs');

const M = '<<<NOTE-BLOCK>>>', D = '<<<REPLY-DRAFT>>>', W = '<<<REPLY-WORDS>>>', O = '<<<REPLY-INSTRUCTIONS>>>';
const FEEDBACK_MARK = '<<<REPLY-FEEDBACK>>>';
const SUMMARY = '### Reply agent feedback';
const plain = value => JSON.parse(JSON.stringify(value));
const systemText = value => typeof value === 'string' ? value : JSON.stringify(value ?? '');
const feedback = (request, answer) => [M, FEEDBACK_MARK, JSON.stringify({ request, answer })].join('\n');
const rawFeedback = body => [M, FEEDBACK_MARK, body].join('\n');
const related = (summary, passage) => [M, summary, D, JSON.stringify([passage])].join('\n');
const words = (summary, passage) => [M, W, summary, D, JSON.stringify([passage])].join('\n');
const omitted = list => [M, O, JSON.stringify(list)].join('\n');
const input = (f, text) => { const box = f.q('textarea'); box.value = text; box.fire('input'); };
const transcription = text => text.match(/<transcription>\n([\s\S]*?)\n<\/transcription>/)?.[1] || '';
const turn = f => { const key = 'item:claude:sess1@replyEmoji'; f.ctx.opcReply.open({ star: { key }, who: 'assistant', text: 'Ship the retry fix.' }); return key; };
const answerBlocks = blocks => blocks.filter(b => b.summary === SUMMARY);
const texts = blocks => blocks.filter(b => b.draft).map(b => b.draft).join('\n\n');
const sourceTexts = blocks => texts(blocks.filter(b => b.summary !== SUMMARY));
const noCarrier = blocks => assert.ok(blocks.every(b => !/<<<(?:NOTE-BLOCK|REPLY-DRAFT|REPLY-WORDS|REPLY-INSTRUCTIONS|REPLY-FEEDBACK)>>>/.test(b.summary)),
  'a machine carrier became an ordinary block summary');

const REQUEST = 'Give me an emoji score for that answer, Reply agent, one to eight.';
const SOURCE = 'The retry fix looks right. ' + REQUEST;

test('valid feedback is a separate checked words block, never a draft quotation', () => {
  const R = page().ctx.opcReply;
  const blocks = plain(R.writerBlocks(related('### Retry fix', SOURCE) + '\n' + feedback(REQUEST, '8️⃣'), SOURCE));
  assert.equal(blocks.length, 2);
  assert.equal(blocks[0].draft, SOURCE);
  assert.deepEqual(blocks[1], { kind: 'words', summary: SUMMARY, draft: '8️⃣' });
  assert.ok(!SOURCE.includes('8️⃣'), 'the supplied answer is not a source quotation, so it needed the feedback carrier');
  noCarrier(blocks);
});

test('bare machine marker lines keep the real writer shape usable without repeated block delimiters', () => {
  const output = related('### Retry fix', SOURCE) + '\n' + FEEDBACK_MARK + '\n' +
    JSON.stringify({ request: REQUEST, answer: '9️⃣' }) + '\n' + O + '\n[]';
  const blocks = plain(page().ctx.opcReply.writerBlocks(output, SOURCE));
  assert.deepEqual(blocks.map(b => b.draft), [SOURCE, '9️⃣']);
  assert.equal(answerBlocks(blocks).length, 1);
  noCarrier(blocks);
});

for (const [label, answer] of [['keycap eight', '8️⃣'], ['keycap one', '1️⃣'], ['ordinary thumbs-up', '👍']]) {
  test('feedback accepts a supplied emoji-only answer: ' + label, () => {
    const blocks = plain(page().ctx.opcReply.writerBlocks(related('### Retry fix', SOURCE) + '\n' + feedback(REQUEST, answer), SOURCE));
    const own = answerBlocks(blocks);
    assert.equal(own.length, 1);
    assert.deepEqual(own[0], { kind: 'words', summary: SUMMARY, draft: answer });
  });
}

test('several feedback blocks produce at most one answer', () => {
  const output = related('### Retry fix', SOURCE) + '\n' + feedback(REQUEST, '8️⃣') + '\n' + feedback(REQUEST, '7️⃣');
  const blocks = plain(page().ctx.opcReply.writerBlocks(output, SOURCE));
  const own = answerBlocks(blocks);
  assert.equal(own.length, 1, 'more than one supplied answer reached the blocks');
  assert.ok(['8️⃣', '7️⃣'].includes(own[0].draft));
  assert.equal(blocks.filter(b => b.draft).length, 2, 'the related draft and one feedback answer only');
  noCarrier(blocks);
});

test('a malformed feedback block before a valid one still yields one supplied answer', () => {
  const output = feedback(REQUEST, 'eight out of eight') + '\n' + feedback(REQUEST, '7️⃣');
  const blocks = plain(page().ctx.opcReply.writerBlocks(output, REQUEST));
  const own = answerBlocks(blocks);
  assert.equal(own.length, 1);
  assert.equal(own[0].draft, '7️⃣');
  assert.equal(sourceTexts(blocks), REQUEST);
});

test('absent feedback adds no answer and loses no source', () => {
  const blocks = plain(page().ctx.opcReply.writerBlocks(related('### Retry fix', SOURCE), SOURCE));
  assert.equal(answerBlocks(blocks).length, 0);
  assert.equal(sourceTexts(blocks), SOURCE);
  noCarrier(blocks);
});

const MALFORMED = [
  ['not JSON', 'not JSON at all'],
  ['empty answer', JSON.stringify({ request: REQUEST, answer: '' })],
  ['prose answer', JSON.stringify({ request: REQUEST, answer: 'eight out of eight' })],
  ['emoji with words', JSON.stringify({ request: REQUEST, answer: '👍 but only just' })],
  ['two answer lines', JSON.stringify({ request: REQUEST, answer: '👍\n👍' })],
  ['number answer', JSON.stringify({ request: REQUEST, answer: 8 })],
  ['missing request', JSON.stringify({ answer: '8️⃣' })],
  ['empty request', JSON.stringify({ request: '', answer: '8️⃣' })],
];
for (const [label, body] of MALFORMED) {
  test('malformed feedback adds no fake answer and keeps the source: ' + label, () => {
    const blocks = plain(page().ctx.opcReply.writerBlocks(rawFeedback(body), REQUEST));
    assert.equal(answerBlocks(blocks).length, 0);
    assert.equal(blocks.length, 1, 'the unusable carrier left a block of its own');
    assert.equal(blocks[0].kind, 'words');
    assert.equal(blocks[0].draft, REQUEST);
    noCarrier(blocks);
  });
}

for (const [label, body] of [
  ['an extra field', JSON.stringify({ request: REQUEST, answer: '8️⃣', prose: 'An invented paragraph.' })],
  ['text after the object', JSON.stringify({ request: REQUEST, answer: '8️⃣' }) + '\n\nAn invented paragraph.'],
]) {
  test('invented prose in the feedback carrier cannot reach the message: ' + label, () => {
    const blocks = plain(page().ctx.opcReply.writerBlocks(rawFeedback(body), REQUEST));
    assert.ok(!JSON.stringify(blocks).includes('An invented paragraph'), 'the invented prose reached a block');
    const own = answerBlocks(blocks);
    assert.ok(own.length <= 1, 'more than one answer came from one carrier');
    if (own.length) assert.equal(own[0].draft, '8️⃣');
    assert.equal(sourceTexts(blocks), REQUEST);
    noCarrier(blocks);
  });
}

test('an unknown request witness is refused even with an emoji answer', () => {
  const blocks = plain(page().ctx.opcReply.writerBlocks(feedback('Please rate this answer with one emoji.', '8️⃣'), REQUEST));
  assert.equal(answerBlocks(blocks).length, 0);
  assert.equal(blocks.length, 1);
  assert.equal(blocks[0].draft, REQUEST);
});

test('exact source order and unrelated content survive alongside feedback', () => {
  const unrelated = 'Unrelated: water the garden before Friday.';
  const source = 'Topic one: ship the retry fix.\n\n' + unrelated + '\n\n' + REQUEST;
  const output = related('### Retry fix', 'Topic one: ship the retry fix.') + '\n' + words('### Garden', unrelated) + '\n' + feedback(REQUEST, '👍');
  const blocks = plain(page().ctx.opcReply.writerBlocks(output, source));
  const own = answerBlocks(blocks);
  assert.equal(own.length, 1);
  assert.equal(own[0].draft, '👍');
  assert.equal(sourceTexts(blocks), source, 'his unrelated words and their order were not preserved exactly');
  assert.equal(blocks[0].draft, 'Topic one: ship the retry fix.');
  assert.equal(blocks[1].draft, unrelated);
});

test('a trailing source emoji line survives a conflicting removal and suppresses a second answer', () => {
  const source = REQUEST + '\n\n8️⃣';
  const output = words('### His words', REQUEST) + '\n' + feedback(REQUEST, '7️⃣') + '\n' + omitted(['8️⃣']);
  const blocks = plain(page().ctx.opcReply.writerBlocks(output, source));
  assert.equal(answerBlocks(blocks).length, 0, 'a second generated feedback line was added');
  assert.equal(sourceTexts(blocks), source, 'the trailing source emoji was removed');
  assert.ok(!JSON.stringify(blocks).includes('7️⃣'), 'the suppressed supplied answer reached the blocks');
  assert.equal((sourceTexts(blocks).match(/8️⃣/g) || []).length, 1);
});

test('the exact request witness survives when the model lists it as a removed direction', () => {
  const output = feedback(REQUEST, '👍') + '\n' + omitted([REQUEST]);
  const blocks = plain(page().ctx.opcReply.writerBlocks(output, REQUEST));
  const own = answerBlocks(blocks);
  assert.equal(own.length, 1);
  assert.equal(own[0].draft, '👍');
  assert.equal(sourceTexts(blocks), REQUEST, 'the request witness was removed from his words');
});

for (const [form, source] of [
  ['role, the block writer', 'Block writer, give me one emoji for that answer.'],
  ['name, Refine agent', 'Refine agent, answer with one emoji rating for that answer.'],
  ['name, Reply agent', 'Reply agent, give me one emoji score for that answer.'],
]) {
  test('an explicit request addressed by ' + form + ' is admitted', () => {
    const blocks = plain(page().ctx.opcReply.writerBlocks(related('### Feedback ask', source) + '\n' + feedback(source, '👍'), source));
    const own = answerBlocks(blocks);
    assert.equal(own.length, 1);
    assert.equal(own[0].draft, '👍');
    assert.equal(sourceTexts(blocks), source);
  });
}

test('ordinary unsupported prose still cannot enter the message, with or without a valid answer', () => {
  const source = 'The retry fix looks right. Give me one emoji, Reply agent.';
  const request = 'Give me one emoji, Reply agent.';
  const R = page().ctx.opcReply;
  const alone = plain(R.writerBlocks(related('### Retry fix', 'An invented paraphrase of his words.'), source));
  assert.deepEqual(alone.map(b => b.draft), [source]);
  assert.ok(alone.every(b => b.kind === 'words'));
  assert.ok(!JSON.stringify(alone).includes('An invented paraphrase'));
  const mixed = plain(R.writerBlocks(related('### Retry fix', 'An invented paraphrase of his words.') + '\n' + feedback(request, '👍'), source));
  assert.ok(!JSON.stringify(mixed).includes('An invented paraphrase'), 'the unsupported prose reached a draft beside the answer');
  assert.equal(answerBlocks(mixed).length, 1);
  assert.equal(sourceTexts(mixed), source);
});

test('manual selection checks feedback by default, keeps its kind and words, and Send carries it unchanged', async () => {
  const source = 'The retry fix looks right. Score it, Reply agent, with one emoji from one to eight.';
  const request = 'Score it, Reply agent, with one emoji from one to eight.';
  const output = related('### Retry fix', source) + '\n' + feedback(request, '8️⃣');
  const f = page({ writerText: output }), key = turn(f);
  input(f, source);
  const r = f.ctx.opcReply.reply(key);
  f.q('.opc-note-save').click(); await settle();
  const rows = f.q('.opc-note-picker-list').children;
  assert.equal(rows.length, 2);
  assert.equal(rows[0].querySelector('input').checked, false, 'a related block is not checked by default');
  assert.equal(rows[1].querySelector('input').checked, true, 'the feedback words block is checked by default');
  f.q('.opc-note-picker-ok').click(); await settle();
  const pill = r.pills.find(p => p.summary === SUMMARY);
  assert.ok(pill);
  assert.equal(pill.kind, 'words');
  assert.equal(pill.text, '8️⃣');
  assert.equal(pill.unread, undefined, 'the supplied answer is not a newly written draft requiring another read');
  assert.ok([...Array(f.ctx.localStorage.length)].some((_, i) => {
    const value = f.ctx.localStorage.getItem(f.ctx.localStorage.key(i));
    return value && value.includes('"kind":"words"') && value.includes('8️⃣');
  }), 'the feedback kind and answer did not reach the existing durable Reply owner');
  f.ctx.opcReply.close();
  f.ctx.opcReply.configure({ prefix: 'test_replies_v1:' });
  f.ctx.opcReply.open({ star: { key } });
  const again = f.ctx.opcReply.reply(key).pills.find(p => p.summary === SUMMARY);
  assert.equal(again.kind, 'words', 'a fresh read dropped the kind');
  assert.equal(again.text, '8️⃣', 'a fresh read dropped the supplied answer');
  f.q('.opc-note-save').click(); await settle();
  assert.equal(f.state.sends.length, 1);
  assert.equal(f.state.sends[0], '8️⃣', 'the existing Send owner changed the supplied emoji line');
});

test('RA&B auto-send carries a writer-produced feedback answer once, as its own words-only section', async () => {
  const output = related('### Retry fix', SOURCE) + '\n' + feedback(REQUEST, '8️⃣');
  const f = page({ exposeReplyChain: true, refineText: transcription, writerText: output });
  const key = turn(f);
  input(f, SOURCE);
  const r = f.ctx.opcReply.reply(key);
  assert.equal(await f.ctx.replyChainForTest(r, 'whole', 'short', true), 'written');
  await settle();
  assert.equal(f.state.sends.length, 1);
  const sections = f.state.sends[0].split('\n\n---\n\n');
  assert.equal(sections.length, 2);
  assert.ok(sections[0].endsWith(SOURCE));
  assert.equal(sections[1], '8️⃣', 'the supplied answer is not its own unchanged words-only section');
  assert.equal((f.state.sends[0].match(/8️⃣/g) || []).length, 1);
  assert.equal(f.ctx.opcReply.waiting(r.key), false);
});

test('RA&B auto-send with a cleanup-produced answer adds no second feedback line', async () => {
  const source = 'The retry fix looks right. Give me an emoji score, Reply agent, one to eight.';
  const request = 'Give me an emoji score, Reply agent, one to eight.';
  const clean = source + '\n\n8️⃣';
  const output = words('### His words', clean) + '\n' + feedback(request, '7️⃣');
  const f = page({ exposeReplyChain: true, refineText: raw => transcription(raw) + '\n\n8️⃣', writerText: output });
  const key = turn(f);
  input(f, source);
  const r = f.ctx.opcReply.reply(key);
  assert.equal(await f.ctx.replyChainForTest(r, 'whole', 'short', true), 'written');
  await settle();
  assert.equal(f.state.sends.length, 1);
  assert.equal(f.state.sends[0], clean, 'the cleaned source did not go out as his one words section');
  assert.equal((f.state.sends[0].match(/8️⃣/g) || []).length, 1, 'the cleanup answer was duplicated');
  assert.ok(!f.state.sends[0].includes('7️⃣'), 'a second supplied answer was added beside the cleanup answer');
  assert.ok(!f.state.sends[0].includes(SUMMARY));
});

for (const mode of ['short', 'full']) {
  test('prompt: direct ' + mode + ' without cleanup asks the writer for the feedback carrier and its rules', async () => {
    const source = 'The retry fix looks right. Give me one emoji, Reply agent.';
    const request = 'Give me one emoji, Reply agent.';
    const output = related('### Retry fix', source) + '\n' + feedback(request, '👍');
    const f = page({ writerText: output }), key = turn(f);
    input(f, source);
    f.q(mode === 'short' ? '.opc-note-save' : '.opc-reply-full').click();
    await settle(120);
    assert.equal(f.bodies('refine').length, 0, 'the direct writer must not need a cleanup');
    assert.equal(f.state.writers.length, 1);
    const req = f.state.writers[0], all = systemText(req.system) + '\n' + req.user;
    assert.match(all, /<<<REPLY-FEEDBACK>>>/);
    assert.match(all, /"request"/);
    assert.match(all, /"answer"/);
    assert.match(req.system, /feedback/i);
    assert.match(req.system, /emoji/i);
    assert.match(req.system, /prose/i, 'the writer rules lost the no-prose answer limit');
    assert.match(req.system, /already[\s\S]{0,220}emoji|emoji[\s\S]{0,220}already/i, 'the writer rules lost the "source already has an emoji answer" limit');
  });
}

test('prompt: the Reply instruction Refine context grants emoji feedback to either Reply agent', async () => {
  const f = page(), key = turn(f);
  input(f, 'Reply agent, give me one emoji for that answer.');
  f.q('.opc-note-refine').click(); await settle();
  const body = f.bodies('refine')[0];
  const all = body.text + '\n' + systemText(body.body.system);
  assert.match(all, /REPLY MODE/);
  assert.match(all, /feedback/i);
  assert.match(all, /emoji/i);
  assert.match(all, /(?:feedback[\s\S]{0,260}(?:Reply agent|block writer|cleanup agent)|(?:Reply agent|block writer|cleanup agent)[\s\S]{0,260}feedback)/i,
    'the routing rule does not name the Reply agents that may receive the request');
});

test('selection Refine keeps the surrounding source and carries only the supplied emoji result', async () => {
  const request = 'Block writer, give your rating as one emoji.';
  const before = 'Keep this prefix.\n\n', after = '\n\nKeep this suffix.';
  const source = before + request + after, f = page({ refineText: raw => transcription(raw) + '\n\n8️⃣' });
  const key = turn(f); input(f, source);
  const box = f.q('textarea');
  box.focus(); box.setSelectionRange(before.length, before.length + request.length);
  f.q('.opc-note-refine').click(); await settle();
  const body = f.bodies('refine')[0];
  assert.equal(transcription(body.text), request);
  assert.match(body.text, /<draft-before>\nKeep this prefix/);
  assert.match(body.text, /<draft-after>[\s\S]*Keep this suffix/);
  assert.match(systemText(body.body.system), /EXPLICIT EMOJI FEEDBACK IN REPLY/);
  assert.equal(f.ctx.opcReply.reply(key).instruction.text, before + request + '\n\n8️⃣' + after);
});

test('After --- RA&B keeps the prefix and sends an existing cleanup answer without another writer answer', async () => {
  const before = 'Keep this earlier point.\n\n---\n\n', request = 'Refine agent, give your rating as one emoji.';
  const source = before + request, clean = source + '\n\n8️⃣';
  const f = page({ exposeReplyChain: true, refineText: raw => transcription(raw) + '\n\n8️⃣',
    writerText: words('### His words', clean) + '\n' + feedback(request, '7️⃣') });
  const key = turn(f); input(f, source);
  assert.equal(await f.ctx.replyChainForTest(f.ctx.opcReply.reply(key), 'break', 'short', true), 'written');
  await settle();
  assert.equal(transcription(f.bodies('refine')[0].text), request);
  assert.deepEqual(f.state.sends, [clean]);
  assert.ok(!f.state.sends[0].includes('7️⃣'));
});

for (const [label, make] of [
  ['a related pill', source => related('### The retry fix', source)],
  ['a words-only pill', source => words('### His words', source)],
]) {
  test('prompt: ' + label + ' Refine context grants the same emoji-feedback routing rule', async () => {
    const source = 'The retry fix looks right.';
    const f = page({ writerText: make(source) }), key = turn(f);
    input(f, source);
    f.q('.opc-note-save').click(); await settle();
    assert.equal(f.ctx.opcReply.reply(key).pills.length, 1);
    f.q('.opc-note-refine').click(); await settle();
    const body = f.bodies('refine').at(-1);
    assert.ok(body, 'no pill Refine request was made');
    const all = body.text + '\n' + systemText(body.body.system);
    assert.match(all, /replying-to/);
    assert.match(all, /feedback/i);
    assert.match(all, /(?:feedback[\s\S]{0,260}(?:Reply agent|block writer|cleanup agent)|(?:Reply agent|block writer|cleanup agent)[\s\S]{0,260}feedback)/i);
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
  f.q('.opc-note-refine').click(); await settle();
  const note = f.bodies('refine').at(-1);
  assert.ok(note, 'no Note Refine request was made');
  const all = note.text + '\n' + systemText(note.body.system);
  assert.doesNotMatch(all, /<<<REPLY-FEEDBACK>>>/);
  assert.doesNotMatch(all, /feedback/i, 'the Reply feedback routing leaked into NOTE MODE');
  const main = vm.runInContext('String(REFINE_DEFAULT_SYSTEM_PROMPT)', f.ctx);
  assert.doesNotMatch(main, /<<<REPLY-FEEDBACK>>>|Reply agent feedback/i);
  assert.doesNotMatch(main, /feedback/i, 'the Reply feedback routing leaked into the main Refine scope');
});
