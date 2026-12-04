const test = require('node:test');
const assert = require('node:assert/strict');
const { page, settle } = require('./dictation-scopes-fixture.cjs');
// Optional external evidence input keeps the real incident text out of repository history.
const F = require(process.env.REPLY_SOURCE_FIXTURE || './fixtures/reply-brain-dump.cjs');
const plain = value => JSON.parse(JSON.stringify(value));
const input = (f, text) => { const box = f.q('textarea'); box.value = text; box.fire('input'); };
const turn = f => {
  const key = 'item:claude:sess1@brainDump';
  f.ctx.opcReply.open({ star: { key }, who: 'assistant', text: 'Ship the fix.' });
  return key;
};
const transcription = text => text.match(/<transcription>\n([\s\S]*?)\n<\/transcription>/)?.[1] || '';
const block = (text, summary = '### The fix\nShip the fix.') => F.M + '\n' + summary + '\n' + F.D + '\n' + JSON.stringify([text]);

test('the mixed Reply is source-backed, in order, with only explicit agent directions removed', () => {
  const f = page(), R = f.ctx.opcReply;
  const blocks = plain(R.writerBlocks(F.output, F.source));
  assert.equal(blocks.length, 2);
  assert.equal(blocks[0].draft, F.related);
  assert.deepEqual(blocks[1], { kind: 'words', summary: blocks[1].summary, draft: F.words });
  assert.match(blocks[1].summary, /^### /);
  assert.equal(R.section({}, { ...blocks[1], text: blocks[1].draft }), F.words);
  assert.ok(!blocks.some(b => b.draft.includes(F.before) || b.draft.includes(F.after)));
  assert.match(blocks[1].draft, /confirm, confirm, confirm, confirm, confirm, confirm/);
});

for (const returned of ['', 'A rewritten answer.', '<thinking_mode>\nPrivate reasoning.\n</thinking_mode>',
  F.M + '\n### A topic\n' + F.D + '\n["A paraphrase not in the source."]',
  F.M + '\n' + F.O + '\nnot JSON']) {
  test('unusable writer attribution keeps the exact source in a words-only block: ' + JSON.stringify(returned).slice(0, 45), () => {
    const R = page().ctx.opcReply, blocks = plain(R.writerBlocks(returned, F.source));
    assert.ok(blocks.length);
    assert.equal(blocks.filter(b => b.draft).map(b => b.draft).join('\n\n'), F.source);
    assert.ok(blocks.filter(b => b.draft).every(b => b.kind === 'words'));
  });
}

test('a writer that omits the brain dump cannot erase it, even if it returns a valid related draft', () => {
  const R = page().ctx.opcReply;
  const returned = block(F.related) + '\n' + F.M + '\n' + F.O + '\n' + JSON.stringify([F.before, F.after]);
  const blocks = plain(R.writerBlocks(returned, F.source));
  assert.deepEqual(blocks.map(b => b.draft), [F.related, F.words]);
  assert.equal(blocks[1].kind, 'words');
});

test('source order, repeats, overlapping claims, invented removals and legacy exact drafts are lossless', () => {
  const R = page().ctx.opcReply, source = 'First. Repeat. Repeat. Last.';
  const returned = block('Last.') + '\n' + block('First.') + '\n' + block('Repeat.') + '\n' +
    F.M + '\n' + F.O + '\n["Invented direction.", "First."]';
  const blocks = plain(R.writerBlocks(returned, source));
  assert.equal(blocks.map(b => b.draft).join(' '), source, 'source order wins; an overlapping omission does not delete a draft');
  assert.equal(blocks.filter(b => b.draft === 'Repeat.').length, 2, 'the second occurrence still survives');
  assert.equal(R.writerBlocks(F.M + '\n### Topic\n' + F.D + '\nFriday, too soon?', 'Friday, too soon?')[0].draft, 'Friday, too soon?');
});

test('a tool call combines related summaries but keeps unrelated words separate', () => {
  const R = page().ctx.opcReply;
  const returned = block('First.', '### First\nFirst summary.') + '\n' + F.M + '\n' + F.W + '\n### New topic\n' +
    F.D + '\n["New topic."]\n' + block('Second.', '### Second\nSecond summary.');
  const blocks = plain(R.writerBlocks(returned, 'First. Second. New topic.', true));
  assert.equal(blocks.length, 2);
  assert.equal(blocks[0].draft, 'First.\n\nSecond.');
  assert.match(blocks[0].summary, /First summary.[\s\S]*Second summary/);
  assert.equal(blocks[1].kind, 'words');
  assert.equal(blocks[1].draft, 'New topic.');
});

test('RA&B auto-send carries unrelated source words into the Manager message, with no summary above them', async () => {
  const f = page({ exposeReplyChain: true, refineText: transcription, writerText: F.output });
  const key = turn(f); input(f, F.source); const r = f.ctx.opcReply.reply(key);
  assert.equal(await f.ctx.replyChainForTest(r, 'whole', 'short', true), 'written');
  await settle();
  assert.equal(f.state.sends.length, 1);
  const sections = f.state.sends[0].split('\n\n---\n\n');
  assert.equal(sections.length, 2);
  assert.ok(sections[0].endsWith(F.related));
  assert.equal(sections[1], F.words, 'no quote, overview, earlier-turn wrapper or generated heading is sent');
  assert.ok(!f.state.sends[0].includes(F.before) && !f.state.sends[0].includes(F.after));
  assert.equal(f.state.writers.length, 1);
  assert.ok(f.state.writers[0].user.includes(F.source), 'the selected fixture is actual writer input, not just documentation');
  assert.equal(f.ctx.opcReply.waiting(r.key), false);
});

test('manual selection checks the words-only block and preserves its kind through saved state and Send', async () => {
  const f = page({ writerText: F.output }), key = turn(f);
  input(f, F.source); const r = f.ctx.opcReply.reply(key); f.q('.opc-note-save').click(); await settle();
  const rows = f.q('.opc-note-picker-list').children;
  assert.equal(rows.length, 2);
  assert.equal(rows[1].querySelector('input').checked, true);
  rows[0].querySelector('input').checked = true; rows[0].querySelector('input').fire('change');
  f.q('.opc-note-picker-ok').click(); await settle();
  assert.equal(r.pills[1].kind, 'words');
  assert.equal(r.pills[1].unread, undefined, 'his exact source is not a newly written draft requiring another read');
  assert.equal(f.q('.opc-note-save').textContent, 'Send · 2', 'the checked words-only block goes with a manual Send without another tap');
  assert.ok([...Array(f.ctx.localStorage.length)].some((_, i) => {
    const value = f.ctx.localStorage.getItem(f.ctx.localStorage.key(i));
    return value && value.includes('"kind":"words"') && value.includes('confirm, confirm, confirm');
  }), 'the words-only kind and source words reached the existing durable Reply owner');
  f.ctx.opcReply.close();
  f.ctx.opcReply.configure({ prefix: 'test_replies_v1:' });
  f.ctx.opcReply.open({ star: { key } });
  assert.equal(f.ctx.opcReply.reply(key).pills[1].kind, 'words', 'a fresh read retains the kind');
  assert.equal(f.ctx.opcReply.reply(key).pills[1].text, F.words, 'a fresh read retains the exact words');
  f.q('.opc-note-save').click(); await settle();
  assert.equal(f.state.sends.length, 1);
  assert.equal(f.state.sends[0].split('\n\n---\n\n')[1], F.words);
});

test('fallback sends Dan\'s own literal reasoning-tag discussion as his words, not as writer reasoning', async () => {
  const source = 'Please investigate why <thinking_mode>this tag</thinking_mode> appeared in my reply.';
  const f = page({ exposeReplyChain: true, refineText: transcription, writerText: '<thinking_mode>\nA model thought.\n</thinking_mode>' });
  const key = turn(f); input(f, source);
  await f.ctx.replyChainForTest(f.ctx.opcReply.reply(key), 'whole', 'short', true);
  await settle();
  assert.deepEqual(f.state.sends, [source]);
});

test('surrounding marker spaces do not turn a words-only block into a summary', () => {
  const R = page().ctx.opcReply;
  const returned = F.M + '\n  ' + F.W + '  \n### New topic\n' + F.D + '\n["My new topic."]';
  assert.deepEqual(plain(R.writerBlocks(returned, 'My new topic.')), [{ kind: 'words', summary: '### New topic', draft: 'My new topic.' }]);
});

test('a reply launched from a tool call can be entirely unrelated, with no call summary in the sent message', async () => {
  const output = F.M + '\n' + F.W + '\n### A new topic\n' + F.D + '\n' + JSON.stringify([F.words]);
  const f = page({ exposeReplyChain: true, refineText: transcription, writerText: output,
    kind: 'call', item: 'A tool call: Bash · completed\n\nInput:\n{"command":"true"}\n\nOutput:\nDone.' });
  const key = 'item:claude:sess1@callBrainDump';
  f.ctx.opcReply.open({ star: { key }, who: 'call', tool: 'Bash', text: 'An earlier tool call.' });
  input(f, F.words);
  await f.ctx.replyChainForTest(f.ctx.opcReply.reply(key), 'whole', 'short', true);
  await settle();
  assert.deepEqual(f.state.sends, [F.words]);
  assert.match(f.state.writers[0].user, /If his entire message is on new\ntopics, write only words-only blocks/);
});
