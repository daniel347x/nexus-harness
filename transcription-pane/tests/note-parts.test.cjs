// A written note's parts in plain Node, no page: the three fixed label lines the writer's prompt asks for, the strict
// check that decides whether a saved note may carry the checksum envelope (note-editor.js noteParts / writerNoteText),
// and the envelope itself: <!-- app-note-parts:v1 sha256=HEX --> over the UTF-8 bytes of the exact body after it.
// The memory ingest splits a freshly generated note on the three labels and skips the label lines and the --- separators;
// the header lets it tell such a note from one edited by hand since. A legacy, unlabelled reply saves exactly as before.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const crypto = require('node:crypto');
const read = file => fs.readFileSync(path.join(__dirname, '../static', file), 'utf8');
const sha256 = text => crypto.createHash('sha256').update(text, 'utf8').digest('hex');

const ctx = { TextEncoder, console, crypto: crypto.webcrypto };
vm.createContext(ctx);
vm.runInContext(read('refine-defaults.js') + '\n' + read('refine-settings.js') + '\n' + read('context-service.js') + '\n' +
  read('edit-records.js') + '\n' + read('note-editor.js') + '\n;globalThis.__t = { labels: NOTE_WRITER_LABELS, lines: NOTE_WRITER_LABEL_LINES, ' +
  'prompt: NOTE_WRITER_SYSTEM_PROMPT, short: NOTE_WRITER_SHORT_ADDITION, view: NOTE_WRITER_VIEW_ADDITION, task: NOTE_WRITER_TASK, ' +
  'user: NOTE_WRITER_USER_ADDITION, call: NOTE_WRITER_CALL_ADDITION, mark: NOTE_WRITER_BLOCK_MARK };', ctx);
const P = ctx.opcNoteEditor.noteParts, T = ctx.__t, E = ctx.opcNoteEditor.engine;
const L = T.labels;
const body = (...blocks) => blocks.join('\n\n---\n\n');
const labelled = { overview: L.overview + '\nThe note holds two topics.', dan: L.dan + '\nHis own words, kept.', topic: L.topic + '\n### A heading\nIts summary.' };

test('the three labels are exactly the contract, in one table, and the writer prompt asks for them alone', () => {
  assert.deepEqual({ ...L }, { dan: "**Dan's words:**", topic: '**Topic summary:**', overview: '**Opening overview:**' });
  assert.deepEqual([...T.lines], [L.dan, L.topic, L.overview], 'one table, three exact lines');
  for (const [name, label] of Object.entries(L)) assert.ok(T.prompt.includes(label), name + ' is in the prompt');
  // Every part gets one of them, alone on its line; no best-effort label of the model's own is allowed.
  const words = T.prompt.replace(/\s+/g, ' ');
  for (const asked of ['THE LABELS (fixed: exactly these three lines, and no others)', 'no other label, no reworded variant, no',
    'best-effort label of your own', 'Every part of a note you write begins with one of these three lines',
    'There are no other parts: everything in a note you write is one of these three',
    'comes AFTER its **Topic summary:** line, never as the block\'s first line and never above a label'])
    assert.ok(words.includes(asked), asked);
  assert.ok(!words.includes('gets no label line') && !words.includes('a short label or heading'), 'no arbitrary label and no part outside the three');
  // The labels stay in the saved note, in every mode's texts.
  for (const [name, text] of [['short', T.short], ['view', T.view], ['task', T.task], ['user', T.user], ['call', T.call]]) assert.ok(text.includes(L.dan) || text.includes(L.topic), name);
  const shortWords = T.short.replace(/\s+/g, ' ');
  assert.ok(shortWords.includes('A NOTE keeps its three fixed label lines exactly as given (never shortened, reworded, dropped or given other words)') &&
    shortWords.includes('A REPLY keeps its own shape instead') && shortWords.includes('no note label lines at all'), 'short is conditional: a note keeps its labels, a reply its own shape');
  assert.ok(T.task.includes(L.overview) && T.task.includes(L.dan) && T.task.includes(L.topic), 'the task shape shows every label');
  assert.ok(T.task.indexOf('**Dan\'s words:**') < T.task.indexOf('**Topic summary:**') && T.task.indexOf('### A few words naming the topic') > T.task.indexOf('**Topic summary:**'),
    'his words first, then the summary; the heading after its label');
});

test('strictly labelled: every block begins with one of the three exact lines, the note included', () => {
  assert.equal(P.strict(labelled.overview), true, 'the overview block alone is labelled');
  assert.equal(P.strict(body(labelled.overview, labelled.topic)), true);
  assert.equal(P.strict(body(labelled.dan, labelled.topic)), true, 'his words first, then the topic summary');
  assert.equal(P.strict('  \n\n' + labelled.topic + '\n\n'), true, 'blank lines around the note are not content');
  assert.equal(P.strict('### A heading\n' + labelled.topic), false, 'a heading above the first label: untyped text before a label');
  assert.equal(P.strict(body(labelled.topic, 'A block with no label.')), false, 'a later block without a label');
  assert.equal(P.strict('A note with no labels at all.'), false);
  assert.equal(P.strict(''), false);
  assert.equal(P.strict('**Summary:**\nAn invented label.'), false, 'only the three exact lines count');
  assert.equal(P.strict('**Topic summary:** extra\nA label line with text after it.'), false, 'the label stands alone on its line');
  assert.equal(P.strict('  ' + L.topic + '\nA label indented.'), false, 'the label starts its line, as the ingest reads it');
  assert.equal(P.strict(L.topic + '  \nA label with trailing spaces.'), false, 'nothing follows the label on its line, spaces included');
  assert.deepEqual([...P.blocks(body(labelled.dan, labelled.topic)).map(part => part[0])], [L.dan, L.topic]);
});

test('the envelope: the one exact header, the SHA-256 of the body after it, byte for byte', async () => {
  const note = body(labelled.overview, labelled.dan + '\n' + labelled.topic + '\n### Heading\nSummary of the topic.', labelled.topic + '\nSecond.');
  const sealed = await P.seal(note);
  const [header, ...rest] = sealed.split('\n');
  assert.match(header, /^<!-- app-note-parts:v1 sha256=[0-9a-f]{64} -->$/);
  assert.equal(header, P.header(sha256(note)), 'the header carries the SHA-256 of the whole remaining body');
  assert.equal(rest.join('\n'), note, 'the body after the header is untouched, byte for byte');
  const envelope = P.envelope(sealed);
  assert.deepEqual({ hex: envelope.hex, body: envelope.body }, { hex: sha256(note), body: note });
  assert.equal(P.envelope(note), null, 'a note without the header has no envelope');
  assert.equal(P.envelope('<!-- app-note-parts:v1 sha256=xyz -->\n' + note), null, 'only a real hex digest is one');
});

test('a later manual edit no longer matches: the same note with one byte changed hashes differently', async () => {
  const note = body(labelled.dan, labelled.topic);
  const sealed = await P.seal(note), hex = P.envelope(sealed).hex;
  const edited = sealed.replace('Its summary.', 'Its summary!');
  assert.equal(P.envelope(edited).hex, hex, 'the header a manual edit leaves behind still names the old bytes');
  assert.notEqual(sha256(P.envelope(edited).body), hex, 'and the edited body no longer matches it');
  // Appending a line, deleting a blank line or changing a label all break it in the same way.
  for (const change of [sealed + '\nMore.', sealed.replace('\n\n---\n\n', '\n---\n'), sealed.replace(L.topic, '**Topic Summary:**')])
    assert.notEqual(sha256(P.envelope(change).body), hex, 'changed: ' + JSON.stringify(change.slice(-30)));
});

test('the saved note: OK joins with --- lines and ✍️ then Save joins a call with blank lines, both sealed alike', async () => {
  const blocks = [labelled.overview, labelled.dan + '\n' + labelled.topic];
  const joined = await P.join(blocks);
  assert.equal(P.envelope(joined).body, body(...blocks), 'a note\'s blocks keep the --- separators OK has always used');
  assert.equal(P.envelope(joined).hex, sha256(body(...blocks)));
  const call = [labelled.dan + '\n' + labelled.topic];
  const one = await P.join(call, 'call');
  assert.equal(P.envelope(one).body, call[0], 'a tool call\'s one block, no --- inside it');
  assert.equal(P.envelope(one).hex, sha256(call[0]));
  // The same blocks through the ordinary picker and through ✍️ then Save produce the same note.
  assert.equal(await P.join(blocks), await E.writerNoteText(blocks));
});

test('a legacy or unlabelled reply saves exactly as before, with no envelope and no warning', async () => {
  const legacy = ['**Retry bug** fixed.', 'Pricing still open.', 'Deploy on Friday.'];
  assert.equal(await P.join(legacy), legacy.join('\n\n---\n\n'), 'the old join, byte for byte');
  assert.equal(await P.seal('A plain note with no labels.'), 'A plain note with no labels.');
  assert.equal(await P.seal('### Heading first\nThen text.'), '### Heading first\nThen text.');
  // A strict note whose blocks are picked apart by Dan (one section unchecked) is still strictly labelled, and seals.
  const picked = await P.join([labelled.topic]);
  assert.equal(P.envelope(picked).hex, sha256(labelled.topic));
});

test('the labels survive the block parsing and the joins, untouched', async () => {
  const mark = T.mark;
  const reply = [mark, L.overview, 'Overview.', mark, L.dan, 'His words.', L.topic, '### H', 'Summary.'].join('\n');
  const blocks = E.parseBlocks(reply);
  assert.deepEqual([...blocks.map(block => block.split('\n')[0])], [L.overview, L.dan]);
  assert.equal(blocks[1], L.dan + '\nHis words.\n' + L.topic + '\n### H\nSummary.', 'the label lines are kept in the block');
  const sealed = await P.join(blocks), parsed = P.envelope(sealed);
  assert.equal(parsed.hex, sha256(parsed.body));
  for (const label of [L.overview, L.dan, L.topic]) assert.ok(parsed.body.split('\n').includes(label), 'still a line of its own: ' + label);
});
