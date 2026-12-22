const test = require('node:test');
const assert = require('node:assert/strict');
const {page, settle} = require('./dictation-scopes-fixture.cjs');

const key = 'item:claude:sess1@retained-controls';
const BOX = 'reply:' + key;
function open(options = {}, sheet = false, who = 'assistant') {
  const f = page(options);
  f.ctx.opcReply.configure({sheet});
  f.ctx.opcReply.open({star: {key}, who, tool: who === 'call' ? 'Bash' : '', text: 'The source turn.'});
  const c = f.ctx.opcComposer.get();
  const input = text => {const box = f.q('textarea'); box.value = text; box.fire('input'); return box;};
  return {...f, c, input};
}
const definitions = node => Object.fromEntries(node.querySelector('.opc-reply-help-list').children
  .filter(n => n.tagName === 'DT').map(n => {
    const all = node.querySelector('.opc-reply-help-list').children;
    return [n.textContent, all[all.indexOf(n) + 1].textContent];
  }));
const uniqueChips = f => {
  const seen = new Set(), out = [];
  for (const chip of f.document.body.querySelectorAll('.opc-plan-pill')) {
    if (seen.has(chip.dataset.blockId)) continue;
    seen.add(chip.dataset.blockId); out.push(chip);
  }
  return out;
};

test('Reply retains phone-only contextual help with current action descriptions and no whole-reply Delete', () => {
  const desktop = open();
  assert.ok(!desktop.q('.opc-reply-help'));
  const f = open({}, true);
  f.q('.opc-reply-help').click();
  const help = f.q('.opc-reply-help-sheet'), rows = definitions(help);
  assert.deepEqual(Object.keys(rows), ['🎙 Record and refine', 'Topic pills', 'Send', '⤢ / ⤡']);
  assert.match(rows['🎙 Record and refine'], /ElevenLabs Scribe/);
  assert.match(rows['🎙 Record and refine'], /Each chunk refines as you go; when idle, headings and topic pills update automatically/);
  assert.match(rows['Topic pills'], /Selected by default/);
  assert.match(rows['Topic pills'], /Press and hold a pill to include or exclude it/);
  assert.match(rows.Send, /If nothing changed since the last plan, Send goes immediately; otherwise it runs one quick final pass first/);
  assert.match(rows['⤢ / ⤡'], /A larger view of this message/);
  assert.ok(!Object.keys(rows).some(k => /delete/i.test(k)), 'phone Help lists no whole-reply Delete control');
  assert.doesNotMatch(help.textContent, /Delete reply|✍️ Short|R\/A\/B|RA&B|After ---|picker/);
  assert.match(help.textContent, /Tap to close/);
  assert.ok(f.document.activeElement === f.q('textarea'));
});

test('Reply help closes on input or when the view closes, not when unrelated status repaints', async () => {
  const f = open({}, true);
  f.input('Words for the speaking box.');
  f.q('.opc-reply-help').click();
  assert.ok(f.q('.opc-reply-help-sheet'));
  f.ctx.opcReply.refreshDestination();
  assert.ok(f.q('.opc-reply-help-sheet'), 'a destination repaint keeps help open');
  f.input('Words after typing more.');
  assert.ok(!f.q('.opc-reply-help-sheet'), 'typing in the speaking box closes help');
  f.q('.opc-reply-help').click();
  assert.ok(f.q('.opc-reply-help-sheet'));
  f.q('.opc-note-save').click();
  await f.c.settled();
  assert.equal(f.ctx.opcReply.isOpen(), false);
  assert.ok(!f.q('.opc-reply-help-sheet'), 'the closed view takes its help sheet with it');
});

test('Reply retains tool-call context and only the two Two-Box controls without changing source ownership', async () => {
  const f = open({}, false, 'call');
  const ta = f.q('textarea');
  assert.match(ta.placeholder, /about this tool call/);
  assert.match(f.q('.opc-note-title').textContent, /the Bash tool call/);
  assert.match(f.q('.opc-dictation-mic').textContent, /Record and refine/);
  assert.equal(f.q('.opc-note-save').textContent, 'Send');
  assert.equal(f.q('.opc-note-save').disabled, true, 'an empty Reply cannot Send');
  assert.equal(f.q('.opc-note-refine'), null);
  assert.equal(f.q('.opc-note-ras'), null);
  assert.equal(f.q('.opc-reply-full'), null);
  assert.equal(f.q('.opc-note-after'), null);
  f.input('Explain the failure.');
  await f.advance(1600);
  await f.c.settled();
  assert.equal(f.state.plans.length, 1);
  assert.match(f.state.plans[0].system, /AT MOST ONE "related" block/);
  assert.match(JSON.stringify(f.state.plans[0].user), /The keyboard button stays big while nothing records/);
  const chips = uniqueChips(f);
  assert.equal(chips.length, 1);
  assert.equal(f.q('.opc-note-save').textContent, 'Send · 1');
  assert.equal(f.q('.opc-note-save').disabled, false);
  f.q('.opc-note-save').click();
  await f.c.settled();
  assert.equal(f.state.sends.length, 1);
  assert.match(f.state.sends[0], /↩ REPLY TO AN EARLIER TOOL CALL/);
  assert.match(f.state.sends[0], /your `Bash` tool call/);
  assert.match(f.state.sends[0], /Explain the failure\./);
});

test('Reply a restored long draft keeps its end caret and a plan pill preview never moves the speaking box caret or scroll', async () => {
  const text = Array.from({length: 40}, (_, i) => 'Line ' + i + ' of a long draft.').join('\n');
  const planText = JSON.stringify({
    blocks: [
      {id: 'b1', kind: 'words', heading: 'First half', ranges: [[1, 20]], glue: []},
      {id: 'b2', kind: 'words', heading: 'Second half', ranges: [[21, 40]], glue: []},
    ],
    omit: [], feedback: null,
  });
  const store = new Map(), first = page({storage: store, planText});
  first.ctx.opcReply.open({star: {key}, who: 'assistant', text: 'The source turn.'});
  const firstComposer = first.ctx.opcComposer.get();
  const firstBox = first.q('textarea'); firstBox.value = text; firstBox.fire('input');
  await first.advance(1600);
  await firstComposer.settled();
  assert.equal(uniqueChips(first).length, 2);
  first.ctx.opcReply.close();
  await firstComposer.destroy();

  const f = page({storage: store});
  f.ctx.opcReply.open({star: {key}, who: 'assistant', text: 'The source turn.'});
  const c = f.ctx.opcComposer.get();
  const box = f.q('textarea');
  assert.ok(box.classList.contains('opc-note-text'), 'the speaking box is the one uncropped textarea');
  assert.equal(box.value, text);
  assert.equal(box.selectionStart, text.length, 'a reopened long draft keeps its caret at the end');
  assert.equal(box.selectionEnd, text.length);
  assert.equal(f.state.events.length, 0, 'reload starts no pass');
  const chips = uniqueChips(f);
  assert.equal(chips.length, 2);
  box.setSelectionRange(10, 10);
  box.scrollTop = 123;
  f.tap(chips[1]);
  assert.equal(chips[1].dataset.active, 'true');
  assert.equal(chips[1].dataset.selected, 'true', 'tapping previews without deselecting');
  assert.equal(box.value, text, 'previewing a pill never edits the speaking box');
  assert.equal(box.selectionStart, 10);
  assert.equal(box.selectionEnd, 10);
  assert.equal(box.scrollTop, 123);
});

test('Reply thinking reminders mark the Record and refine control, and the Two-Box controls keep their action descriptions', () => {
  const f = open(), settings = f.ctx.opcRefineSettings();
  const mic = f.q('.opc-dictation-mic'), save = f.q('.opc-note-save');
  assert.equal(save.textContent, 'Send');
  assert.equal(save.disabled, true);
  assert.match(mic.textContent, /🎙 Record and refine/);
  assert.equal(mic.dataset.idleLabel, 'Record and refine');
  assert.match(mic.title, / · ElevenLabs Scribe$/);
  assert.equal(mic.getAttribute('aria-label'), f.c.recorderLine());
  assert.equal(f.q('.opc-reply-close').title, 'Close Reply, keeping its words and any work already running.');
  assert.equal(f.q('.opc-reply-delete').textContent, 'Delete reply');
  assert.equal(f.q('.opc-structure-cancel').textContent, '✕ Cancel send');
  assert.equal(f.q('.opc-note-undo').title, 'Undo the last Refine or structure edit.');
  assert.equal(f.q('.dr-restore').title, 'Restore the last deleted draft from the one bin slot.');
  assert.equal(f.q('.opc-plan-pills').getAttribute('aria-label'), 'Planned topic pills');
  assert.equal(f.q('textarea').getAttribute('aria-label'), 'Your words');
  assert.equal(f.q('textarea').placeholder, 'Speak or type your reply…');
  f.input('Keep these words.');
  // Before any planner pass runs, no dummy pill is synthesized: Send is enabled without a fake pill count.
  assert.equal(save.textContent, 'Send');
  assert.equal(f.q('.opc-plan-pills').hidden, true);
  assert.equal(save.disabled, false);
  assert.equal(save.dataset.refineWarning, undefined);
  // The shared thinking reminder marks the dictation control; the old max preference never overrides Refine thinking.
  f.ctx.opcRefineSettings = () => ({...settings, thinking: 'xhigh'});
  f.ctx.localStorage.setItem('refine_note_writer_thinking', 'max');
  f.q('textarea').fire('input');
  assert.equal(mic.dataset.refineWarning, 'orange');
  assert.equal(save.dataset.refineWarning, undefined, 'the Send control carries no thinking reminder');
  assert.equal(mic.disabled, false);
  assert.equal(save.disabled, false);
  f.ctx.opcRefineSettings = () => ({...settings, thinking: 'max'});
  f.q('textarea').fire('input');
  assert.equal(mic.dataset.refineWarning, 'red');
  f.ctx.opcRefineSettings = () => ({...settings, thinking: 'medium'});
  f.q('textarea').fire('input');
  assert.equal(mic.dataset.refineWarning, undefined);
  // Re-painting never doubles the ElevenLabs suffix, even when the base tooltip already names ElevenLabs.
  const baseTitle = f.c.recorderLine();
  assert.equal(mic.title, baseTitle + ' · ElevenLabs Scribe');
  f.q('textarea').fire('input');
  assert.equal(mic.title, baseTitle + ' · ElevenLabs Scribe');
  const elKey = 'item:claude:sess1@retained-elevenlabs';
  f.c.openBox('reply:' + elKey, 'reply', null, 'ElevenLabs reply',
    {key: elKey, ref: null, turn: {who: 'assistant', speaker: '', time: null, title: '', session: 'claude:sess1', excerpt: 'Earlier message.'}});
  f.ctx.opcReply.open({star: {key: elKey}, text: 'Earlier message.'});
  const elMic = f.q('.opc-dictation-mic'), elBase = f.c.recorderLine();
  assert.ok(elBase.includes('ElevenLabs'), 'the base tooltip itself mentions ElevenLabs');
  assert.equal(elMic.title, elBase + ' · ElevenLabs Scribe');
  f.q('textarea').value = 'trigger repaint';
  f.q('textarea').fire('input');
  assert.equal(elMic.title, elBase + ' · ElevenLabs Scribe');
});

test('Reply whole-text Refine leaves its caret at the result end rather than the old start position', async () => {
  for (const answer of ['The whole cleaned text.', 'raw whole words']) {
    const f = open({refineText: answer});
    const box = f.input('raw whole words');
    box.focus(); box.setSelectionRange(0, 0);
    f.ctx.opcReply.shortcut('refine');
    await f.c.settled();
    assert.equal(box.value, answer);
    assert.equal(box.selectionStart, box.value.length);
    assert.equal(box.selectionEnd, box.value.length);
    assert.equal(f.state.sends.length, 0);
  }
});
