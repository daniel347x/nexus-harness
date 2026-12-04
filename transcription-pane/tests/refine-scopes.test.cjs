// Every Refine scope's own fixed wording: the emoji line granted in NOTE MODE and both REPLY MODE forms, the heading guidance in
// the note's NOTE BEFORE (as in the edit box's DRAFT BEFORE), a View note's own subject, and Dan's own words kept verbatim by the
// note writer and the reply writer's drafts (Manager-Session-333).
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const read = file => fs.readFileSync(path.join(__dirname, '../static', file), 'utf8');
const ctx = vm.createContext({ console, setTimeout, clearTimeout, AbortController, TextEncoder, TextDecoder, URL });
vm.runInContext(read('refine-defaults.js'), ctx);
vm.runInContext(read('refine-core.js'), ctx);
const get = name => vm.runInContext(name, ctx);

test('the emoji line is granted in NOTE MODE and in both REPLY MODE forms, word for word the same', () => {
  const grant = get('REFINE_EMOJI_GRANT').join('\n');
  assert.match(grant, /THE EMOJI LINE IS YOURS HERE TOO/);
  assert.match(grant, /a standing request made earlier, in this text or the\ncontext, counts/);
  for (const name of ['REFINE_NOTE_MODE_PREAMBLE', 'REPLY_MODE_INSTRUCTION', 'REPLY_MODE_MESSAGE'])
    assert.ok(get(name).includes(grant), name);
  assert.match(get('REPLY_MODE_MESSAGE'), /with the same two narrow exceptions \(the\nemoji line, and a directive to you about how to format this text\)/);
  // The source-assignment writer cannot discard an unaccounted line, even a cleanup sign-off.
  assert.match(get('REPLY_WRITER_SYSTEM_ADDITION'), /Account for all source text/);
});

test('a note\'s NOTE BEFORE carries the heading guidance; NOTE AFTER does not', () => {
  const before = get('REFINE_NOTE_BEFORE_PREAMBLE'), after = get('REFINE_NOTE_AFTER_PREAMBLE');
  assert.match(before, /HEADINGS: do not worry about the headings in it/);
  assert.match(before, /background STRUCTURE pass reviews the whole note/);
  assert.match(before, /by the heading guidance for notes/);
  assert.ok(before.indexOf('HEADINGS:') < before.lastIndexOf('<draft-before>'));
  assert.doesNotMatch(after, /HEADINGS/);
});

test('a View note\'s Refine says it is about a View history, not a session', () => {
  const core = get('globalThis.opcRefineCore');
  const view = core.noteContext({ kind: 'view' }).between.at(-1).text;
  assert.match(view, /one of his View histories: a Workflowy document he opened/);
  assert.doesNotMatch(view, /one of his sessions/);
  assert.match(core.noteContext({ kind: 'session' }).between.at(-1).text, /one of his sessions/);
});

test('the note writer and the reply writer keep Dan\'s own words verbatim', () => {
  const note = get('NOTE_WRITER_SYSTEM_PROMPT'), reply = get('REPLY_WRITER_SYSTEM_ADDITION'), call = get('NOTE_WRITER_CALL_ADDITION');
  assert.match(note, /3\. HIS OWN WORDS: .*Keep them VERBATIM/);
  assert.match(note, /Never summarize,\n {3}condense, shorten, paraphrase or reorder them, even where a stretch rambles/);
  assert.match(note, /Keep the\n {3}commentary verbatim, as in 3, however long it is/);
  assert.doesNotMatch(note, /A light touch where a stretch rambles/);
  assert.match(call, /his own words come first in it under \*\*Dan's words:\*\* \(verbatim, as in 3\)/);
  assert.match(reply, /His words stay VERBATIM: his own words, in his order, however long or rambling/);
  assert.match(reply, /Never summarize,\n {2}condense, shorten, paraphrase, reorder or expand his words/);
  assert.match(reply, /A tiny stub stays a tiny stub/);
  assert.match(reply, /New topics are fully supported, even when NONE/);
  assert.doesNotMatch(reply, /The one exception is a tiny stub|reads thin|fill it in a little|worded for that block/);
});

test('a words-only pill selects message Refine mode without borrowing the old topic as a summary', () => {
  const core = get('globalThis.opcRefineCore');
  const mode = core.replyContext({ turn: 'An earlier topic.', message: true }).between.at(-1).text;
  assert.match(mode, /when empty, this is his own message on a new topic, with no summary/);
  assert.match(mode, /<replying-to>\n\n<\/replying-to>/);
  assert.doesNotMatch(mode, /a second agent/);
  assert.equal(core.replyContext({ turn: 'An earlier topic.' }).between.at(-1).text, get('REPLY_MODE_INSTRUCTION'));
});
