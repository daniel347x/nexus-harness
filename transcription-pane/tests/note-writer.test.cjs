// The two writers' requests in plain Node, no page: note-editor.js writerRequest as the Edit Note window's ✍️ Short and
// ✍️ Full send it, and reply.js blocksRequest as the reply view's blocks send it. Full mode is the request as it was before
// short mode existed, byte for byte: fixtures/note-writer-golden.json was recorded from main (8a8267d) from the inputs in
// fixtures/note-writer-cases.json. Short mode is exactly that request plus NOTE_WRITER_SHORT_ADDITION at the end of the
// system prompt and NOTE_WRITER_SHORT_REMINDER as one last part after the task, and nothing else.
// Only an intentional change of the full prompts rewrites the golden: GOLDEN=write node --test transcription-pane/tests/note-writer.test.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const crypto = require('node:crypto');
const read = file => fs.readFileSync(path.join(__dirname, '../static', file), 'utf8');
const CASES = require('./fixtures/note-writer-cases.json').cases;
const GOLDEN_FILE = path.join(__dirname, 'fixtures/note-writer-golden.json');

// The real defaults, the Edit Note window's engine and the reply view, as the page loads them; neither file touches a page
// dependency until it is used.
const ctx = { TextEncoder, console };
vm.createContext(ctx);
vm.runInContext(read('refine-defaults.js') + '\n' + read('note-editor.js') + '\n' + read('reply.js') + '\n;globalThis.__texts = { addition: NOTE_WRITER_SHORT_ADDITION, ' +
  'reminder: NOTE_WRITER_SHORT_REMINDER, system: NOTE_WRITER_SYSTEM_PROMPT, reply: REPLY_WRITER_SYSTEM_ADDITION, mark: NOTE_WRITER_BLOCK_MARK, draft: REPLY_DRAFT_MARK };', ctx);
const E = ctx.opcNoteEditor.engine, R = ctx.opcReply, T = ctx.__texts;
// Each case as its own writer sends it: the note by writeNote's call, the reply by writeBlocks's (no mode: the call before short mode).
const request = (c, mode) => c.kind === 'reply' ? R.blocksRequest(c.key, c.data, c.existing, mode)
  : mode === undefined ? E.writerRequest(c.open, c.data, c.existing) : E.writerRequest(c.open, c.data, c.existing, { mode });
const digest = text => ({ sha256: crypto.createHash('sha256').update(text, 'utf8').digest('hex'), bytes: Buffer.byteLength(text, 'utf8') });

if (process.env.GOLDEN === 'write') {
  const golden = JSON.parse(fs.readFileSync(GOLDEN_FILE, 'utf8'));
  golden.cases = Object.fromEntries(Object.entries(CASES).map(([name, c]) => { const r = request(c, 'full'); return [name, { system: digest(r.system), user: digest(r.user) }]; }));
  fs.writeFileSync(GOLDEN_FILE, JSON.stringify(golden, null, 2) + '\n');
}
const GOLDEN = JSON.parse(fs.readFileSync(GOLDEN_FILE, 'utf8'));

test('every case has its golden, and the golden no case', () => {
  assert.deepEqual(Object.keys(GOLDEN.cases).sort(), Object.keys(CASES).sort());
  assert.ok(Object.keys(CASES).length >= 7);
});

test('full mode is the request both writers sent before short mode, byte for byte (the golden from main)', () => {
  for (const [name, c] of Object.entries(CASES)) {
    for (const mode of ['full', undefined]) {
      const r = request(c, mode);
      assert.deepEqual({ system: digest(r.system), user: digest(r.user) }, GOLDEN.cases[name], name + ' (' + (mode || 'no mode') + ')');
    }
  }
});

test('short mode is the full request plus exactly the two short texts, and nothing else', () => {
  for (const [name, c] of Object.entries(CASES)) {
    const full = request(c, 'full'), short = request(c, 'short');
    assert.equal(short.system, full.system + T.addition, name + ': system');
    assert.equal(short.user, full.user + '\n\n' + T.reminder, name + ': user');
    assert.ok(!short.system.includes('{{') && !short.user.slice(full.user.length).includes('{{'), name + ': nothing left unfilled');
  }
});

test('any mode but short is full', () => {
  const c = CASES['note-item-empty'], full = request(c, 'full');
  for (const mode of ['', 'SHORT', 'medium', null]) assert.deepEqual(E.writerRequest(c.open, c.data, c.existing, { mode }), full, String(mode));
  assert.deepEqual(R.blocksRequest(CASES['reply-blank'].key, CASES['reply-blank'].data, '', 'tiny'), request(CASES['reply-blank'], 'full'));
});

test('a reply\'s short request keeps its own rules: the note prompt, the reply addition, then the short addition', () => {
  const short = request(CASES['reply-instruction'], 'short'), at = text => short.system.indexOf(text);
  assert.equal(at(T.system.replaceAll('{{block_mark}}', T.mark)), 0);
  assert.ok(at('THIS TIME THE BLOCKS ARE FOR A REPLY') > 0 && at('THIS TIME THE BLOCKS ARE FOR A REPLY') < at('THIS TIME: SHORT SUMMARIES'));
  assert.ok(short.system.endsWith(T.addition) && short.system.includes('EVERY block opens with its own heading') && short.system.includes(T.draft));
  assert.ok(short.user.includes(T.mark + '\n### A few words naming the first topic') && short.user.endsWith(T.reminder));
});

test('the short addition is one short addition asking what Dan asked, never a copy of the prompt', () => {
  const words = T.addition.replace(/\s+/g, ' ');
  assert.ok(T.addition.length < 2200 && T.reminder.length < 300, 'short: ' + T.addition.length + ' + ' + T.reminder.length);
  for (const line of T.system.split('\n').filter(l => l.length > 40)) assert.ok(!T.addition.includes(line), 'copied: ' + line);
  for (const asked of ['ONE QUARTER', 'loose guide with wide variance', 'nearly verbatim', 'at a tenth', 'no right or wrong', 'one click away',
    'place it at a glance among many', 'the one fact that places it', 'not every figure', 'how you split the subject into blocks', 'the block marker',
    'a draft is his, never shortened', 'full summary']) assert.ok(words.includes(asked), asked);
});
