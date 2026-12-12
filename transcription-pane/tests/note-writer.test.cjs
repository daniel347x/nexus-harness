// The two writers' requests in plain Node, no page: note-editor.js writerRequest as the Edit Note window's ✍️ Short and
// ✍️ Full send it, and reply.js blocksRequest as the reply view's blocks send it. Full mode is the request without the
// short texts, byte for byte: fixtures/note-writer-golden.json pins it from the inputs in fixtures/note-writer-cases.json
// (re-recorded only on a deliberate change of the full prompt; its "recorded" says why each time). Short mode is exactly that request plus NOTE_WRITER_SHORT_ADDITION at the end of the
// system prompt and NOTE_WRITER_SHORT_REMINDER as one last part after the task, and nothing else.
// The subject's kind (subjectKind, as writeNote and writeBlocks now read it from the context): an assistant's message is still that
// golden, byte for byte; Dan's own message is the same request plus its one section; a tool call has its input and its output in the
// places of the conversation before and after it, around the call, no conversation, and asks for exactly one block.
// The note's parts' fixed labels (NOTE_WRITER_LABELS) stay in the prompt, and the shared short and call texts are conditional:
// a note keeps its labels, a reply its own heading and draft marker. Only an intentional change of the full prompts rewrites the golden:
// GOLDEN=write node --test transcription-pane/tests/note-writer.test.cjs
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
const catalog = JSON.parse(fs.readFileSync(path.join(__dirname, '../../config/models.json'), 'utf8'));
vm.runInContext(read('refine-defaults.js') + '\n' + read('refine-settings.js'), ctx);
ctx.opcModelDescriptors.hydrate({ schema_version: 1, models: catalog });
vm.runInContext(read('context-service.js') + '\n' + read('edit-records.js') + '\n' + read('note-editor.js') + '\n' + read('reply.js') + '\n;globalThis.__texts = { addition: NOTE_WRITER_SHORT_ADDITION, ' +
  'reminder: NOTE_WRITER_SHORT_REMINDER, system: NOTE_WRITER_SYSTEM_PROMPT, reply: REPLY_WRITER_SYSTEM_ADDITION, mark: NOTE_WRITER_BLOCK_MARK, draft: REPLY_DRAFT_MARK, ' +
  'userNote: NOTE_WRITER_USER_ADDITION, userReply: REPLY_WRITER_USER_ADDITION, callNote: NOTE_WRITER_CALL_ADDITION, callReply: REPLY_WRITER_CALL_ADDITION, ' +
  'callReminder: NOTE_WRITER_CALL_REMINDER, replyCallReminder: REPLY_WRITER_CALL_REMINDER, itemPreamble: NOTE_WRITER_ITEM_PREAMBLE, replyItemPreamble: REPLY_WRITER_ITEM_PREAMBLE };', ctx);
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

test('full mode is the base request byte for byte against its deliberately maintained golden', () => {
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

test('a reply\'s short request keeps its source-backed rules without inheriting note classification, then the short addition', () => {
  const short = request(CASES['reply-instruction'], 'short'), at = text => short.system.indexOf(text);
  assert.equal(at(T.system.replaceAll('{{block_mark}}', T.mark)), -1);
  assert.equal(at('THIS TIME THE BLOCKS ARE FOR A REPLY'), 0);
  assert.ok(at('THIS TIME THE BLOCKS ARE FOR A REPLY') < at('THIS TIME: SHORT SUMMARIES'));
  assert.ok(short.system.endsWith(T.addition) && short.system.includes('EVERY content block opens with its own heading') && short.system.includes(T.draft));
  assert.ok(short.user.includes(T.mark + '\n### A few words naming the first topic') && short.user.endsWith(T.reminder));
  // The shared short text is conditional: a note keeps its labels, a reply its heading and draft marker instead.
  const words = short.system.replace(/\s+/g, ' ');
  assert.ok(words.includes('A NOTE keeps its three fixed label lines exactly as given') &&
    words.includes('A REPLY keeps its own shape instead: its ### heading, words-only marker when present') &&
    words.includes('no note label lines at all') && words.includes('A reply\'s blocks are not notes: they carry no label lines'));
});

test('a reply\'s call reminder names its own first line, never a note\'s label', () => {
  const data = { kind: 'call', item: 'A tool call: Bash\n\nOutput:\n12 passed', history: '', after: '' }, reminder = T.callReminder.replaceAll('{{block_mark}}', T.mark);
  const replyCall = R.blocksRequest(REPLY_KEY, data, 'does it hurt us?', 'short', 'call'), noteCall = sent({ open: NOTE_OPEN, data, existing: '' }, 'short', 'call');
  const replyReminder = T.replyCallReminder.replaceAll('{{block_mark}}', T.mark);
  for (const [r, tail] of [[replyCall, replyReminder], [noteCall, reminder]]) assert.ok(r.user.includes(tail) && r.user.indexOf(tail) > r.user.indexOf('===== YOUR TASK'), 'the subject-specific reminder, after the task');
  assert.match(replyReminder, /If his entire message is on new\ntopics, write only words-only blocks, with no call summary/);
  assert.ok(reminder.includes('a note\'s label line, or a reply\'s ### heading') && !reminder.includes('beginning with its label line'), reminder);
  assert.ok(replyCall.system.includes('A reply\'s blocks are not notes: they carry no label lines'));
});

test('the short addition is one short addition asking what Dan asked, never a copy of the prompt', () => {
  const words = T.addition.replace(/\s+/g, ' ');
  assert.ok(T.addition.length < 2200 && T.reminder.length < 300, 'short: ' + T.addition.length + ' + ' + T.reminder.length);
  for (const line of T.system.split('\n').filter(l => l.length > 40)) assert.ok(!T.addition.includes(line), 'copied: ' + line);
  for (const asked of ['ONE QUARTER', 'loose guide with wide variance', 'nearly verbatim', 'at a tenth', 'no right or wrong', 'one click away',
    'place it at a glance among many', 'the one fact that places it', 'not every figure', 'how you split the subject into blocks', 'the block marker',
    'A NOTE keeps its three fixed label lines exactly as given', 'never shortened', 'full summary']) assert.ok(words.includes(asked), asked);
});

// ---- The subject's kind: an assistant's message, Dan's own message, a tool call.
// As writeNote and writeBlocks now call the composer: the kind read from the context (a session's note has none).
const kindOf = c => c.kind === 'reply' ? E.subjectKind(c.data) : c.open.context.session ? null : E.subjectKind(c.data);
const sent = (c, mode, kind = kindOf(c)) => c.kind === 'reply' ? R.blocksRequest(c.key, c.data, c.existing, mode, kind) : E.writerRequest(c.open, c.data, c.existing, { mode, kind });
// The server's own layout of a tool call's item (note_context.item_text, pinned by tests/test_note_context.py).
const CALL_ITEM = 'A tool call: Bash · completed\nSummary: command: pytest -q tests\n\nInput:\n{"command":"pytest -q tests","timeout":600}\n\nOutput:\n12 passed in 3.2s';
const CALL = { kind: 'call', item: CALL_ITEM, history: '[USER]\nRun the tests now.', after: '[ASSISTANT]\nAll twelve are green.' };
const USER = { kind: 'message', item: 'A message from the user:\nShould we ship Friday? And what about the pricing page?', history: '[ASSISTANT]\nThe retry fix is in.', after: '[ASSISTANT]\nFriday works.' };
const NOTE_OPEN = { context: { item: 'item:opencode:ses_kinds@msg_4/call_1' } }, REPLY_KEY = 'item:opencode:ses_kinds@msg_4';
// The composer's answers live in the page's realm: compared as plain objects of this one.
const plain = r => ({ system: r.system, user: r.user });

test('an assistant\'s message as the writers now call it, its kind read from the context, is still the golden, byte for byte', () => {
  for (const [name, c] of Object.entries(CASES)) {
    assert.ok(kindOf(c) === null || kindOf(c) === 'assistant', name + ': ' + kindOf(c));
    for (const mode of ['full', undefined]) assert.deepEqual({ system: digest(sent(c, mode).system), user: digest(sent(c, mode).user) }, GOLDEN.cases[name], name + ' (' + (mode || 'no mode') + ')');
    const full = request(c, 'full'), short = sent(c, 'short');
    assert.deepEqual(plain(short), { system: full.system + T.addition, user: full.user + '\n\n' + T.reminder }, name + ': short');
  }
  // A message's kind named outright, or one this composer does not know, is the same request.
  const c = CASES['note-item-empty'];
  for (const kind of ['assistant', 'message', 'session', '', 'USER']) assert.deepEqual(plain(sent(c, 'full', kind)), plain(request(c, 'full')), String(kind));
});

test('the subject\'s kind comes from the context the writer reads: a tool call, Dan\'s own message, else an assistant\'s', () => {
  assert.equal(E.subjectKind(CALL), 'call');
  assert.equal(E.subjectKind(USER), 'user');
  assert.equal(E.subjectKind({ kind: 'message', item: 'A message from the user · it was too large to save whole: what the reader allowed is here:\nlong' }), 'user');
  assert.equal(E.subjectKind({ kind: 'message', item: 'A message from the assistant (Manager):\nA message from the user: quoted' }), 'assistant');
  assert.equal(E.subjectKind({ kind: 'message', item: 'A message from the username:\nno' }), 'assistant');
  // Nothing read (a reply falling back on the row's own text): the row says.
  for (const data of [null, undefined, {}, { kind: 'call', item: '' }]) assert.equal(E.subjectKind(data, 'call'), 'call');
  assert.equal(E.subjectKind(null), 'assistant');
});

test('Dan\'s own message is the same request plus its one section, in the note and in the reply', () => {
  const note = E.writerRequest(NOTE_OPEN, USER, '', { mode: 'full' }), noteUser = sent({ open: NOTE_OPEN, data: USER, existing: '' }, 'full');
  assert.equal(E.subjectKind(USER), 'user');
  assert.deepEqual(plain(noteUser), { system: note.system + T.userNote, user: note.user });
  assert.ok(noteUser.user.includes('[ASSISTANT]\nThe retry fix is in.') && noteUser.user.includes('<subject>\nA message from the user:'), 'the conversation and the message as ever');
  const shortNote = sent({ open: NOTE_OPEN, data: USER, existing: '' }, 'short');
  assert.deepEqual(plain(shortNote), { system: note.system + T.userNote + T.addition, user: note.user + '\n\n' + T.reminder }, 'short: its addition last');
  const reply = R.blocksRequest(REPLY_KEY, USER, 'Friday, too soon?', 'full'), replyUser = R.blocksRequest(REPLY_KEY, USER, 'Friday, too soon?', 'full', 'user');
  assert.deepEqual(plain(replyUser), { system: reply.system + T.userReply, user: reply.user });
  assert.ok(replyUser.system.indexOf(T.reply) === 0 && replyUser.system.endsWith(T.userReply));
  const words = s => s.replace(/\s+/g, ' ');
  for (const asked of ['DAN\'S OWN MESSAGE', 'what DAN said', '"Dan asked whether …"', 'Never word it as something the assistant or the Manager said', 'never answer or carry out'])
    assert.ok(words(T.userNote).includes(asked), 'note: ' + asked);
  for (const asked of ['FOLLOWING IT UP', 'a follow-up to it', 'what DAN said', 'never "You said …"', 'which of his own earlier words he is coming back to', 'in its draft'])
    assert.ok(words(T.userReply).includes(asked), 'reply: ' + asked);
});

test('a tool call: its input where the conversation before goes, its output where what followed goes, around the call; no conversation; one block', () => {
  const note = sent({ open: NOTE_OPEN, data: CALL, existing: '' }, 'full'), at = text => note.user.indexOf(text);
  assert.equal(E.subjectKind(CALL), 'call');
  assert.equal(note.system, E.writerRequest(NOTE_OPEN, CALL, '', { mode: 'full' }).system + T.callNote, 'the system prompt plus its one section');
  const input = '<input>\n{"command":"pytest -q tests","timeout":600}\n</input>', subject = '<subject>\nA tool call: Bash · completed\nSummary: command: pytest -q tests\n</subject>';
  const output = '<output>\n12 passed in 3.2s\n</output>', task = '===== YOUR TASK =====', reminder = T.callReminder.replaceAll('{{block_mark}}', T.mark);
  assert.ok(at('===== THE TOOL CALL\'S INPUT') === 0 && at(input) > 0 && at(input) < at('===== THE SUBJECT: the tool call this note is about') && at(subject) > at(input) &&
    at('===== THE TOOL CALL\'S OUTPUT') > at(subject) && at(output) > at(subject) && at(task) > at(output) && note.user.endsWith('\n\n' + reminder), 'input · the call · output · task · one block');
  for (const absent of ['Run the tests now.', 'All twelve are green.', '<conversation>', '<after>', 'THE CONVERSATION BEFORE', 'WHAT FOLLOWED', T.itemPreamble.split('\n')[0]])
    assert.ok(!note.user.includes(absent), 'not sent: ' + absent);
  assert.ok(reminder.includes('exactly ONE block') && reminder.includes(T.mark) && !note.user.includes('{{') && !note.system.includes('{{'));
  const short = sent({ open: NOTE_OPEN, data: CALL, existing: '' }, 'short');
  assert.deepEqual(plain(short), { system: note.system + T.addition, user: note.user + '\n\n' + T.reminder }, 'short: one block, then short');
  // Dan's own text still goes, as his words, before the task.
  const own = sent({ open: NOTE_OPEN, data: CALL, existing: 'flaky?' }, 'full');
  assert.ok(own.user.indexOf('<existing-note>\nflaky?\n</existing-note>') > own.user.indexOf(output) && own.user.indexOf('<existing-note>') < own.user.indexOf(task) && own.user.endsWith(reminder));
  // The reply: its own forms, the same wrappers, one block with its heading and any draft.
  const reply = R.blocksRequest(REPLY_KEY, CALL, 'does it hurt us?', 'full', 'call'), message = R.blocksRequest(REPLY_KEY, CALL, 'does it hurt us?', 'full');
  assert.equal(reply.system, message.system + T.callReply);
  assert.ok(reply.user.indexOf(input) >= 0 && reply.user.indexOf(input) < reply.user.indexOf('===== THE SUBJECT: the tool call Dan is replying to') && reply.user.indexOf(output) > reply.user.indexOf(subject) &&
    reply.user.includes('<existing-note>\ndoes it hurt us?\n</existing-note>') && reply.user.includes('### A few words naming the first topic') && reply.user.endsWith(T.replyCallReminder.replaceAll('{{block_mark}}', T.mark)) &&
    !reply.user.includes(T.replyItemPreamble.split('\n')[0]) && !reply.user.includes('Run the tests now.'), 'the reply\'s call request');
  const words = s => s.replace(/\s+/g, ' ');
  for (const asked of ['Never split a tool call into blocks', 'INPUT', 'OUTPUT', 'no conversation is sent', 'They are not background', 'never for you'])
    for (const [name, text] of [['note', T.callNote], ['reply', T.callReply]]) assert.ok(words(text).includes(asked), name + ': ' + asked);
  assert.ok(words(T.callNote).includes('Write EXACTLY ONE block') && words(T.callReply).includes('Write EXACTLY ONE summary block'));
  assert.ok(words(T.callNote).includes('his own words come first in it') && words(T.callReply).includes('its ### heading first, and a draft of Dan\'s words'));
  // Neither section copies the prompt it adds to.
  for (const line of [...T.system.split('\n'), ...T.reply.split('\n')].filter(l => l.length > 40))
    for (const text of [T.userNote, T.userReply, T.callNote, T.callReply]) assert.ok(!text.includes(line), 'copied: ' + line);
});

test('a tool call\'s parts are read from the server\'s layout, either section missing, and an output that mentions an Output section stays the output', () => {
  assert.deepEqual({ ...E.callParts(CALL_ITEM) }, { head: 'A tool call: Bash · completed\nSummary: command: pytest -q tests', input: '{"command":"pytest -q tests","timeout":600}', output: '12 passed in 3.2s' });
  assert.deepEqual({ ...E.callParts('A tool call: Read\n\nOutput:\nfile text') }, { head: 'A tool call: Read', input: '', output: 'file text' });
  assert.deepEqual({ ...E.callParts('A tool call: Edit · running\n(it was starred while it ran: its output (or input) was not final yet)\n\nInput:\n{"a":1}') },
    { head: 'A tool call: Edit · running\n(it was starred while it ran: its output (or input) was not final yet)', input: '{"a":1}', output: '' });
  const kept = 'A tool call: shell\n(only its one-line preview was kept (archived), so its input and output are not here)';
  assert.deepEqual({ ...E.callParts(kept) }, { head: kept, input: '', output: '' });
  assert.deepEqual({ ...E.callParts('A tool call: Bash\n\nInput:\n{"c":"cat log"}\n\nOutput:\nline\n\nInput:\nnot input\n\nOutput:\nstill output') },
    { head: 'A tool call: Bash', input: '{"c":"cat log"}', output: 'line\n\nInput:\nnot input\n\nOutput:\nstill output' });
  assert.deepEqual({ ...E.callParts('A tool call: Bash\n\nInput:\n{"c":"x"}\n[… 4 KB omitted from the middle …]\n{"tail":1}\n\nOutput:\n') }, { head: 'A tool call: Bash', input: '{"c":"x"}\n[… 4 KB omitted from the middle …]\n{"tail":1}', output: '' });
  // A call kept only as its name and status: the subject alone, no empty input or output part.
  const alone = sent({ open: NOTE_OPEN, data: { kind: 'call', item: kept }, existing: '' }, 'full');
  assert.ok(!alone.user.includes('<input>') && !alone.user.includes('<output>') && alone.user.includes('<subject>\n' + kept + '\n</subject>'));
  assert.equal(E.callSaid(CALL), 'with the call’s input and output');
  assert.equal(E.callSaid({ item: 'A tool call: Read\n\nOutput:\nx' }), 'with the call’s output');
  assert.equal(E.callSaid({ item: kept }), 'with the call alone (its input and output were not kept)');
});

test('the reply\'s Refine reads a tool call as a tool call; a message\'s turn is as it always was', () => {
  const rc = { TextEncoder, TextDecoder, AbortController };
  vm.createContext(rc);
  vm.runInContext(read('refine-defaults.js') + '\n' + read('refine-core.js') + '\n;globalThis.__turn = { message: REPLY_TURN_PREAMBLE, call: REPLY_TURN_CALL_PREAMBLE };', rc);
  const core = rc.opcRefineCore, fill = (t, turn) => t.replace('{{turn}}', turn);
  assert.equal(core.replyContext({ turn: 'A message from the assistant:\nHi.' }).between[0].text, fill(rc.__turn.message, 'A message from the assistant:\nHi.'));
  assert.equal(core.replyContext({ turn: 'A message from the assistant:\nHi.', call: false }).between[0].text, fill(rc.__turn.message, 'A message from the assistant:\nHi.'));
  assert.equal(core.replyContext({ turn: CALL_ITEM, call: true }).between[0].text, fill(rc.__turn.call, CALL_ITEM));
  assert.ok(rc.__turn.call.startsWith('===== THE TOOL CALL BEING REPLIED TO (READ-ONLY) =====') && rc.__turn.call.includes('its input and its output'));
});

// A View note (context.view: a saved view's or a Recent root's outer history): its renders are THE SUBJECT under the View preamble,
// the View addition joins the system prompt before short mode's, no conversation goes, and Dan's own text reads as for any note.
// Every golden case above is unchanged (no case has context.view).
test('a View note sends its renders as the subject, with the View addition', () => {
  const V = vm.runInContext('({ add: NOTE_WRITER_VIEW_ADDITION })', ctx), item = E.writerRequest({ context: { item: 'item:x' } }, { item: 'x' }, '');
  const open = { context: { view: { title: 'Root name', renders: [] } } }, data = { item: '===== RENDER 1 of 1 · the root · Root name =====\n# Root name\nBody', history: 'never sent', after: '' };
  const full = E.writerRequest(open, data, ''), short = E.writerRequest(open, data, 'the plan', { mode: 'short', kind: 'call' });
  assert.equal(full.system, item.system + V.add);
  assert.ok(full.user.startsWith('===== THE SUBJECT: a View history “Root name” =====') && full.user.includes('<subject>\n' + data.item + '\n</subject>'));
  assert.ok(!full.user.includes('never sent') && !full.user.includes('<conversation>') && !full.user.includes('<existing-note>'));
  assert.equal(short.system, item.system + V.add + T.addition, 'a kind never applies to a View note; short mode still adds its text last');
  assert.ok(short.user.includes('<existing-note>\nthe plan\n</existing-note>') && short.user.endsWith('\n\n' + T.reminder));
  for (const r of [full, short]) assert.ok(!r.system.includes('{{') && !r.user.includes('{{'));
});

// What the writer reads for a View note: every render through View's own route, in trail order, under its RENDER line (the one Dan
// stood at marked, an unreadable one kept as its name and why), the whole packet fitted to the budget (small renders whole, the
// large cut head and tail around one marked line), read once per window; and the status line's words. Refine never reads it.
test('a View note reads its renders once, in order, fitted to the budget', async () => {
  const asked = [], sizes = { a: 1000, b: 900000, c: 5000 };
  ctx.fetch = async (url, init) => {
    const body = JSON.parse(init.body), key = body.value.node || body.value.dock; asked.push([url, key, body.options]);
    if (key === 'gone') return { ok: false, status: 404, json: async () => ({ error: 'node not found' }) };
    return { ok: true, status: 200, json: async () => ({ markdown: '# ' + key + '\n' + 'x'.repeat(sizes[key]) + 'END-' + key }) };
  };
  const renders = [['the root · A', 'a', true], ['opened from it · B', 'b'], ['opened from it · Gone', 'gone'], ['opened from it · C', 'c']]
    .map(([label, key, here]) => ({ label, request: { kind: 'parcel', value: key === 'b' ? { dock: key } : { node: key }, options: { headings_only: false } }, ...(here ? { here } : {}) }));
  const open = { context: { view: { title: 'A', renders } } }, signal = new AbortController().signal;
  const data = await E.noteConversation(open, {}, signal);
  assert.deepEqual(asked.map(a => a[1]), ['a', 'b', 'gone', 'c']);
  assert.ok(asked.every(a => a[0] === '/api/glimpse/render' && a[2].headings_only === false));
  const lines = data.item.split('\n').filter(l => l.startsWith('===== RENDER'));
  assert.deepEqual(lines, ['===== RENDER 1 of 4 · the root · A · where Dan stopped =====', '===== RENDER 2 of 4 · opened from it · B · cut to fit =====',
    '===== RENDER 3 of 4 · opened from it · Gone · not readable: node not found =====', '===== RENDER 4 of 4 · opened from it · C =====']);
  assert.ok(data.item.includes('END-a') && data.item.includes('END-c') && data.item.includes('END-b'), 'small renders whole, the cut one keeps its end');
  assert.ok(/\[… [\d,]+ characters of this render left out to fit …\]/.test(data.item));
  assert.ok(data.item.length < 400 * 1000 + 2000, 'within the budget');
  assert.deepEqual({ read: data.view.read, total: data.view.total, cut: data.view.cut }, { read: 3, total: 4, cut: 1 });
  assert.equal(await E.noteConversation(open, {}, signal), data, 'read once per window');
  assert.equal(asked.length, 4);
  assert.match(E.contextSaid(open, data), /^with 3 of 4 View renders \(\d+ KB, cut to fit\)$/);
  assert.equal(E.contextSaid(open, null), '(no conversation context)', 'what a View note’s Refine says: it reads nothing');
  ctx.fetch = async () => ({ ok: false, status: 502, json: async () => ({ error: 'daemon down' }) });
  await assert.rejects(E.noteConversation({ context: { view: { title: 'A', renders } } }, {}, signal), /none of its renders could be read \(daemon down\)/);
  await assert.rejects(E.noteConversation({ context: { view: { title: 'A', material: async () => null } } }, {}, signal), /could not be read back/);
  delete ctx.fetch;
});
