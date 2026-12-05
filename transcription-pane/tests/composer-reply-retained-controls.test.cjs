const test = require('node:test');
const assert = require('node:assert/strict');
const {page, settle} = require('./dictation-scopes-fixture.cjs');

const key = 'item:claude:sess1@retained-controls';
const source = 'First exact words. Second exact words.';
const output = '<<<NOTE-BLOCK>>>\n### First topic\nFirst summary.\n<<<REPLY-DRAFT>>>\n["First exact words."]\n' +
  '<<<NOTE-BLOCK>>>\n### Second topic\nSecond summary.\n<<<REPLY-DRAFT>>>\n["Second exact words."]';
function open(options = {}, sheet = false, who = 'assistant') {
  const f = page({writerText: output, ...options});
  f.ctx.opcReply.configure({sheet});
  f.ctx.opcReply.open({star: {key}, who, tool: who === 'call' ? 'Bash' : '', text: 'The source turn.'});
  const c = f.ctx.opcComposer.get();
  const input = text => { const box = f.q('textarea'); box.value = text; box.fire('input'); return box; };
  return {...f, c, input};
}
const definitions = node => Object.fromEntries(node.querySelector('.opc-reply-help-list').children
  .filter(n => n.tagName === 'DT').map(n => {
    const all = node.querySelector('.opc-reply-help-list').children;
    return [n.textContent, all[all.indexOf(n) + 1].textContent];
  }));

test('Reply retains phone-only contextual help with current action descriptions and no whole-reply Delete', () => {
  const desktop = open();
  assert.ok(!desktop.q('.opc-reply-help'));
  const f = open({}, true);
  f.q('.opc-reply-help').click();
  const help = f.q('.opc-reply-help-sheet'), rows = definitions(help);
  assert.equal(help.dataset.step, 'instruction');
  assert.equal(Object.keys(rows)[0], '✍️ Short');
  assert.equal(rows.Refine, f.q('.opc-note-refine').title);
  assert.equal(rows['Delete pill'], f.q('.opc-reply-delete').title);
  assert.match(rows['⤢'], /A larger view of this message/);
  assert.match(rows['✍️ Short'], /Claude drafts your words for that block/);
  assert.match(rows['RA&B'], /complete instruction with only that passage replaced/);
  assert.ok(f.document.activeElement === f.q('textarea'));
});

test('Reply help closes when the shown pill or picker step changes, not when unrelated status repaints', async () => {
  let release;
  const f = open({beforeWriter: () => new Promise(resolve => {release = resolve;})}, true);
  f.input(source);
  f.q('.opc-reply-help').click();
  f.ctx.opcReply.refreshDestination();
  assert.ok(f.q('.opc-reply-help-sheet'));
  f.q('.opc-note-save').click(); await settle();
  assert.ok(!f.q('.opc-reply-help-sheet'));
  f.q('.opc-reply-help').click();
  release(); await f.c.settled();
  assert.ok(!f.q('.opc-reply-help-sheet'));
  assert.ok(f.q('.opc-note-picker').querySelector('.opc-reply-help'));
  f.q('.opc-note-picker').querySelector('.opc-reply-help').click();
  assert.equal(f.q('.opc-reply-help-sheet').dataset.step, 'picker');
});

test('Reply picker retains source draft previews, current tips and working-side desktop placement', async () => {
  const f = open(); f.input(source); f.q('.opc-note-save').click(); await f.c.settled();
  const picker = f.q('.opc-note-picker'), previews = picker.querySelectorAll('.opc-reply-block-draft');
  assert.ok(picker.parentNode === f.q('.opc-note-work'));
  assert.deepEqual(previews.map(n => n.textContent), ['✎ First exact words.', '✎ Second exact words.']);
  assert.match(f.q('.opc-note-picker-ok').title, /Make a pill for each checked block/);
  assert.match(f.q('.opc-note-picker-cancel').title, /your instruction stays/);
  assert.ok(f.document.activeElement === f.q('textarea'));
});

test('Reply picker OK restores textarea focus and each block keeps its heading tooltip read mark and colour ring', async () => {
  const f = open(); f.input(source); f.q('.opc-note-save').click(); await f.c.settled();
  const rows = f.q('.opc-note-picker-list').children;
  rows.forEach(row => {row.querySelector('input').checked = true;});
  rows[1].querySelector('input').focus();
  f.q('.opc-note-picker-ok').click();
  assert.ok(f.document.activeElement === f.q('textarea'));
  const blocks = f.c.state().order['reply:' + key].filter(id => f.c.state().pills[id].role === 'block')
    .map(id => f.q('.opc-reply-pills').querySelector('[data-id="' + id + '"]'));
  assert.equal(blocks[0].querySelector('.dr-label').textContent, 'First topic');
  assert.equal(blocks[0].title, 'First topic\nFirst summary.');
  assert.equal(blocks[0].querySelector('.dr-mark').textContent, '✓');
  assert.equal(blocks[1].querySelector('.dr-mark').textContent, '✎');
  assert.equal(f.q('textarea').dataset.ring, 'true');
  blocks[1].click();
  assert.equal(blocks[1].querySelector('.dr-mark').textContent, '✓');
  assert.equal(f.q('.opc-note-save').textContent, 'Send · 2');
});

test('Reply keeps accessible menu state, RA&B choice descriptions and ordinary pointer dismissal', () => {
  const f = open(); f.input('Current instruction.');
  const menu = f.q('.opc-note-ras-menu'), chain = f.q('.opc-note-ras');
  assert.equal(chain.getAttribute('aria-haspopup'), 'menu');
  assert.equal(chain.getAttribute('aria-expanded'), 'false');
  chain.click();
  assert.equal(chain.getAttribute('aria-expanded'), 'true');
  assert.match(f.q('.opc-reply-rab-whole-short').title, /Selection, else.*exactly as ✍️ Short does/);
  assert.match(f.q('.opc-reply-rab-break-full-send').title, /After --- → Full blocks → Send/);
  f.q('textarea').fire('pointerdown');
  assert.equal(menu.hidden, true);
  assert.equal(chain.getAttribute('aria-expanded'), 'false');
});

test('Reply retains tool-call instruction and writer descriptions without changing source ownership', () => {
  const f = open({}, false, 'call');
  assert.match(f.q('textarea').placeholder, /about this call/);
  assert.match(f.q('.opc-note-save').title, /exactly one for a tool call/);
  assert.match(f.q('.opc-note-refine').title, /what you want to ask/);
  assert.match(f.q('.opc-note-save').title, /its box stays empty/);
});

test('Reply RA&S control remains an actual Cancel while its shown pill Refine is running', async () => {
  let release;
  const f = open({beforeRefine: () => new Promise(resolve => {release = resolve;})});
  f.input('Keep these words.');
  f.q('.opc-note-refine').click(); await settle();
  try {
    assert.equal(f.q('.opc-note-ras').textContent, 'Cancel');
    assert.match(f.q('.opc-note-ras').title, /^Stop this Refine/);
    f.q('.opc-note-ras').click();
    assert.equal(f.q('.opc-note-ras-menu').hidden, true);
    assert.equal(f.state.sends.length, 0);
    assert.equal(f.q('textarea').value, 'Keep these words.');
  } finally {
    release(); await f.c.settled();
  }
});

test('Reply a newly opened long draft keeps its end caret but begins reading at its head', async () => {
  const text = Array.from({length: 40}, (_, i) => 'Line ' + i + ' of a long draft.').join('\n');
  const f = open({writerText: '<<<NOTE-BLOCK>>>\n### Long draft\nSummary.\n<<<REPLY-DRAFT>>>\n' + JSON.stringify([text])});
  const box = f.input(text); box.scrollHeight = 600; box.clientHeight = 100;
  f.q('.opc-note-save').click(); await f.c.settled();
  assert.equal(box.value, text);
  assert.equal(box.selectionStart, text.length);
  assert.equal(box.selectionEnd, text.length);
  assert.equal(box.scrollTop, 0);
  box.scrollTop = 123;
  const id = f.c.state().shown['reply:' + key];
  f.c.plus('reply:' + key); f.input('Other current words.'); f.c.tapPill(id);
  assert.equal(box.scrollTop, 123);
});

test('Reply blank summary keeps the existing empty Send and unticked disabled checkbox faces', async () => {
  const f = open({writerText: '<<<NOTE-BLOCK>>>\n### Blank topic\nAn unanswered topic.'});
  f.q('.opc-note-save').click(); await f.c.settled();
  assert.equal(f.q('textarea').value, '');
  assert.equal(f.q('.opc-note-save').textContent, 'Send');
  assert.equal(f.q('.opc-note-save').disabled, true);
  assert.equal(f.q('.opc-reply-tick').querySelector('input').disabled, true);
  assert.equal(f.q('.opc-reply-tick').querySelector('input').checked, false);
  f.input('Now there are words.');
  assert.equal(f.q('.opc-note-save').disabled, false);
  assert.equal(f.q('.opc-note-save').textContent, 'Send · 1');
  f.input('');
  assert.equal(f.q('.opc-note-save').disabled, true);
  assert.equal(f.q('.opc-reply-tick').querySelector('input').checked, false);
});

test('Reply a real writer refusal keeps exact source and a red reason while user Cancel stays neutral', async () => {
  const refused = open({beforeWriter: () => {throw new Error('a Claude account switch is in progress');}});
  refused.input('Keep the refused instruction.');
  refused.q('.opc-note-save').click(); await refused.c.settled();
  assert.ok(Object.values(refused.c.state().pills).some(p => p.text === 'Keep the refused instruction.'));
  assert.match(refused.q('.opc-note-status').textContent, /a Claude account switch is in progress/);
  assert.equal(refused.q('.opc-note-status').dataset.error, 'true');
  assert.equal(refused.state.sends.length, 0);
  let release;
  const cancelled = open({beforeWriter: () => new Promise(resolve => {release = resolve;})});
  cancelled.input('Keep the cancelled instruction.');
  cancelled.q('.opc-note-save').click(); await settle();
  cancelled.q('.opc-structure-cancel').click(); release(); await cancelled.c.settled();
  assert.ok(Object.values(cancelled.c.state().pills).some(p => p.text === 'Keep the cancelled instruction.'));
  assert.equal(cancelled.q('.opc-note-status').dataset.error, 'false');
  assert.equal(cancelled.state.sends.length, 0);
});

test('Reply Plus opens an empty new instruction with both writers and never overwrites an accounted source', async () => {
  const f = open(); f.input(source);
  const first = f.c.state().shown['reply:' + key];
  f.q('.opc-note-save').click(); await f.c.settled();
  f.q('.opc-note-picker-list').children.forEach(row => {row.querySelector('input').checked = true;});
  f.q('.opc-note-picker-ok').click();
  const blocks = f.c.state().order['reply:' + key].filter(id => f.c.state().pills[id].role === 'block');
  f.q('.dr-add').click();
  const next = f.c.state().shown['reply:' + key];
  assert.notEqual(next, first);
  assert.equal(f.c.state().pills[next].role, 'instruction');
  assert.equal(f.q('textarea').value, '');
  assert.equal(f.q('.opc-note-save').textContent, '✍️ Short');
  assert.equal(f.q('.opc-reply-full').hidden, false);
  assert.equal(f.c.state().pills[first].text, source);
  for (const id of blocks) assert.ok(f.c.state().pills[id]);
  f.input('Second instruction only.');
  f.q('.opc-reply-full').click(); await f.c.settled();
  assert.equal(f.state.writers.length, 2);
  assert.ok(f.state.writers[1].user.includes('<existing-note>\nSecond instruction only.\n</existing-note>'));
  assert.ok(!f.state.writers[1].user.includes('<existing-note>\n' + source));
  assert.equal(f.c.state().pills[first].text, source);
  assert.equal(f.state.sends.length, 0);
});

test('Reply whole-text Refine leaves its caret at the result end rather than the old start position', async () => {
  for (const answer of ['The whole cleaned text.', 'raw whole words']) {
    const f = open({refineText: answer});
    const box = f.input('raw whole words'); box.focus(); box.setSelectionRange(0, 0);
    f.q('.opc-note-refine').click(); await f.c.settled();
    assert.equal(box.value, answer);
    assert.equal(box.selectionStart, box.value.length);
    assert.equal(box.selectionEnd, box.value.length);
  }
});

test('Reply a closed through chain reports its actual stopped or failed outcome without a toast or a Send', async () => {
  for (const failure of [false, true]) {
    const f = open({
      refineText: 'Exact captured words.',
      writerText: '<<<NOTE-BLOCK>>>\n### Answered\n<<<REPLY-DRAFT>>>\n["Exact captured words."]\n<<<NOTE-BLOCK>>>\n### Unanswered',
      ...(failure ? {beforeWriter: () => {throw new Error('writer failed');}} : {}),
    });
    f.input('Exact captured words.');
    f.q('.opc-note-ras').click(); f.q('.opc-reply-rab-whole-short-send').click();
    await f.c.settled();
    assert.equal(f.ctx.opcReply.isOpen(), false);
    assert.equal(f.state.sends.length, 0);
    assert.ok(Object.values(f.c.state().pills).some(p => p.text === 'Exact captured words.'));
    assert.ok(f.state.notices.some(row => row.text.includes(failure ? 'writer failed' : 'RA&B → Send stopped')));
    assert.ok(!f.q('.opc-note-toast'));
  }
});
