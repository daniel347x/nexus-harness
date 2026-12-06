const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const {page, read, settle} = require('./dictation-scopes-fixture.cjs');
const key = 'item:claude:cc-older@reply-view';

function olderFixture() {
  const f = page();
  vm.runInContext(read('manager-order.js') + '\n' + read('older-manager.js'), f.ctx);
  const here = {session: 'claude:cc-older', names: ['Manager-Session-246'], row: {executionId: 'cc-older'}};
  const current = {session: 'claude:cc-current', names: ['Manager-Session-247'], row: {executionId: 'cc-current'}};
  f.ctx.opcReply.configure({host: {
    target: () => ({session: here.session, name: here.names[0]}),
    origin: () => here.row, managerPair: () => ({here, current}),
  }});
  return {...f, open: archived => f.ctx.opcReply.open({star: {key}, archived, title: here.names[0], text: 'The earlier message.'})};
}

test('Reply preserves the older-Manager warning and exact accessible switch state without a blocking question', () => {
  const f = olderFixture();
  f.open(false);
  assert.equal(f.q('.opc-reply-destination').hidden, false);
  assert.equal(f.q('.opc-reply-destination-text')?.textContent, 'This is an older Manager session. Do you still want to target it?');
  const toggle = f.q('.opc-reply-destination-switch');
  assert.equal(toggle.getAttribute('aria-checked'), 'true');
  toggle.click();
  assert.equal(toggle.getAttribute('aria-checked'), 'false');
  assert.match(f.q('.opc-reply-destination-name').textContent, /Manager-Session-247/);
  toggle.click();
  assert.equal(toggle.getAttribute('aria-checked'), 'true');
  assert.match(f.q('.opc-reply-destination-name').textContent, /Manager-Session-246/);
});

test('a live Reply reopen after its archived copy restores the existing older-Manager choice', () => {
  const f = olderFixture();
  f.open(true);
  assert.equal(f.q('.opc-reply-destination').hidden, true);
  f.open(false);
  assert.equal(f.q('.opc-reply-destination').hidden, false);
  assert.equal(f.ctx.opcReply.reply(key).turn.archived, false);
  assert.equal(f.q('.opc-reply-destination-switch').getAttribute('aria-checked'), 'true');
});

test('a partial Reply Send preserves an unchosen blank summary block for reopening and later words', async () => {
  const f = page({writerText: 'First summary.\n<<<NOTE-BLOCK>>>\nSecond summary.'});
  f.ctx.opcReply.open({star: {key}, text: 'Two topics.'});
  const c = f.ctx.opcComposer.get();
  f.q('.opc-note-save').click(); await c.settled();
  for (const row of f.q('.opc-note-picker-list').children) row.querySelector('input').checked = true;
  f.q('.opc-note-picker-ok').click();
  const kept = f.ctx.opcReply.reply(key).pills[1];
  f.q('textarea').value = 'First answer.'; f.q('textarea').fire('input');
  f.q('.opc-note-save').click(); await c.settled();
  assert.equal(f.state.sends.length, 1);
  assert.equal(c.state().pills[kept.id]?.text, '');
  assert.equal(c.state().pills[kept.id]?.meta.summary, 'Second summary.');
  assert.equal(f.ctx.opcReply.waiting(key), true);
  f.ctx.opcReply.open({star: {key}});
  assert.equal(c.state().shown['reply:' + key], kept.id);
  assert.equal(f.q('textarea').value, '');
  assert.equal(f.q('.opc-reply-summary').textContent, 'Second summary.');
});

test('desktop Reply Shift+F11 reproduction: unchecked words block stays pills[0] so pills[1] is active; selecting the second ticked pill sends both texts via app.js Shift+F11', async () => {
  const M = '<<<NOTE-BLOCK>>>';
  const app = read('app.js');
  const keyStart = app.indexOf("document.addEventListener('keydown', (e) => {");
  const keyEnd = app.indexOf('  wireSettings();', keyStart);
  assert.ok(keyStart > 0 && keyEnd > keyStart, 'actual app.js document keydown listener located');
  const keyListenerBody = app.slice(keyStart, keyEnd);

  async function runScenario(pickSecond) {
    const f = page({writerText: `${M}\nFirst summary.\n${M}\nSecond summary.`});
    const docHandlers = {};
    f.document.addEventListener = (type, fn) => { (docHandlers[type] ||= []).push(fn); };
    let mainSends = 0;
    f.ctx.$ = () => null;
    f.ctx.windowOverBox = () => false;
    f.ctx.sendWithStructure = () => { mainSends++; };
    f.ctx.rasChoice = () => {};
    f.ctx.refine = () => {};
    vm.runInContext(keyListenerBody, f.ctx);
    const dispatchKey = init => {
      const ev = { ...init, target: f.document.activeElement, defaultPrevented: false,
        preventDefault() { this.defaultPrevented = true; }, stopPropagation() {} };
      for (const fn of docHandlers.keydown || []) fn(ev);
      return ev;
    };
    const typeReply = t => { const b = f.q('textarea'); b.value = t; b.fire('input'); };
    const toggleCheck = cb => { cb.focus(); cb.checked = !cb.checked; cb.fire('change'); };

    f.ctx.opcReply.open({star: {key}, text: 'First and second topics.'});
    typeReply('Instruction, not ready.');
    dispatchKey({key: 'F4'});
    await settle();
    assert.ok(f.q('.opc-note-picker'), 'F4 on instruction runs Short and opens picker');
    const pickerInputs = f.q('.opc-note-picker-list').querySelectorAll('input');
    assert.equal(pickerInputs.length, 3, 'unmatched instruction words survive as words-only block 0');
    assert.equal(pickerInputs[0].checked, true, 'words-only block starts checked');
    assert.equal(pickerInputs[1].checked, false);
    assert.equal(pickerInputs[2].checked, false);
    for (const cb of pickerInputs) toggleCheck(cb);
    f.q('.opc-note-picker-ok').click();
    await settle();

    const afterOk = f.ctx.opcReply.reply(key);
    const activeAfterOk = afterOk.active;
    assert.equal(afterOk.pills.length, 3, 'unchecked words block stays recoverable as pills[0]');
    assert.equal(afterOk.pills[0].ticked, false);
    assert.equal(afterOk.pills[1].ticked, true);
    assert.equal(afterOk.pills[2].ticked, true);
    assert.equal(activeAfterOk, afterOk.pills[1].id, 'first checked pill (pills[1]) is already active');

    typeReply('First pill.');
    const secondId = pickSecond(afterOk);
    f.q('.opc-reply-pills').querySelector('[data-id="' + secondId + '"]').click();
    await settle();
    typeReply('Second pill.');
    const tick = f.q('.opc-reply-tick').querySelector('input');
    toggleCheck(tick);
    toggleCheck(tick);
    assert.equal(tick.checked, true);

    const ev = dispatchKey({key: 'F11', shiftKey: true});
    await f.ctx.opcComposer.get().settled();
    await settle();
    return {ev, sends: f.state.sends, mainSends, activeAfterOk, secondId, remaining: f.ctx.opcReply.reply(key)?.pills || []};
  }

  // Exact current reply-desktop.html:128 indexing (pills[1]) targets the already-active first chosen pill.
  const broken = await runScenario(r => r.pills[1].id);
  assert.equal(broken.ev.defaultPrevented, true);
  assert.equal(broken.mainSends, 0);
  assert.equal(broken.secondId, broken.activeAfterOk);
  assert.equal(broken.sends.length, 1);
  assert.equal(broken.sends[0].includes('First pill.'), false, 'typing Second pill overwrote First pill in pills[1]');
  assert.equal(broken.sends[0].includes('Second pill.'), true);

  // Selecting the second chosen pill (ticked[1], i.e. pills[2]) joins both texts in one Shift+F11 Send.
  const fixed = await runScenario(r => r.pills.filter(p => p.ticked)[1].id);
  assert.equal(fixed.ev.defaultPrevented, true);
  assert.equal(fixed.mainSends, 0);
  assert.notEqual(fixed.secondId, fixed.activeAfterOk);
  assert.equal(fixed.sends.length, 1);
  assert.ok(fixed.sends[0].includes('First summary.') && fixed.sends[0].includes('First pill.'));
  assert.ok(fixed.sends[0].includes('Second summary.') && fixed.sends[0].includes('Second pill.'));
  assert.ok(!fixed.sends[0].includes('Instruction, not ready.'), 'unchecked words block is not sent');
  assert.equal(fixed.remaining.length, 1, 'only the unchecked words block remains recoverable');
  assert.equal(fixed.remaining[0].text, 'Instruction, not ready.');
});

test('deleting the sole Reply instruction pill keeps the open view in clean empty instruction mode, and Restore leaves no phantom empty pill', () => {
  const f = page();
  f.ctx.opcReply.open({star: {key}, text: 'Earlier message.'});
  const c = f.ctx.opcComposer.get();
  const box = 'reply:' + key;
  const firstId = c.state().shown[box];
  f.q('textarea').value = 'Dictated draft to delete.';
  f.q('textarea').fire('input');
  f.q('.opc-reply-delete').click();

  const afterDelete = c.state();
  const replacementId = afterDelete.shown[box];
  assert.notEqual(replacementId, firstId);
  assert.equal(afterDelete.bin, firstId);
  assert.equal(afterDelete.pills[replacementId].role, 'instruction', 'fresh replacement pill keeps instruction role');
  assert.equal(afterDelete.pills[replacementId].text, '');
  assert.equal(f.q('textarea').value, '');
  assert.equal(f.q('.opc-note-save').textContent, '✍️ Short');
  assert.equal(f.q('.opc-reply-full').hidden, false);
  assert.equal(f.q('.opc-note-ras').textContent, 'RA&B');
  assert.equal(f.q('.opc-reply-tick').hidden, true);

  f.q('.dr-restore').click();
  const afterRestore = c.state();
  assert.equal(afterRestore.shown[box], firstId);
  assert.equal(afterRestore.pills[firstId].text, 'Dictated draft to delete.');
  assert.deepEqual([...afterRestore.order[box]], [firstId], 'temporary empty replacement sweeps when the original instruction is restored');
});

test('Reply RA&B menu renders exactly four .opc-note-ras-choice buttons and four .opc-reply-rab-send buttons, and names ElevenLabs on the microphone tooltip', () => {
  const f = page();
  f.ctx.opcReply.open({star: {key}, text: 'Earlier message.'});
  const menu = f.q('.opc-note-ras-menu');
  const choices = menu.querySelectorAll('.opc-note-ras-choice');
  const sends = menu.querySelectorAll('.opc-reply-rab-send');
  assert.equal(choices.length, 4, 'RA&B opens exactly four choice buttons');
  assert.deepEqual(choices.map(b => b.textContent), [
    'Refine → Short blocks',
    'Refine → Full blocks',
    'After --- → Short blocks',
    'After --- → Full blocks',
  ]);
  assert.equal(sends.length, 4, 'each RA&B row carries its own .opc-reply-rab-send → Send button');
  assert.ok(sends.every(b => b.textContent === '→ Send' && !b.classList.contains('opc-note-ras-choice')));
  const mic = f.q('.opc-dictation-mic');
  const c = f.ctx.opcComposer.get();
  assert.equal(mic.textContent, '🎙 Record');
  const baseTitle = c.recorderLine();
  assert.equal(mic.title, baseTitle + ' · ElevenLabs Scribe');
  // Re-painting never doubles the suffix, and a base title mentioning ElevenLabs still gets suffixed once.
  f.q('textarea').value = 'trigger repaint';
  f.q('textarea').fire('input');
  assert.equal(mic.title, baseTitle + ' · ElevenLabs Scribe');
  const elKey = 'item:claude:sess1@reply-elevenlabs';
  c.openBox('reply:' + elKey, 'reply', null, 'ElevenLabs reply',
    { key: elKey, ref: null, turn: { who: 'assistant', speaker: '', time: null, title: '', session: 'claude:sess1', excerpt: 'Earlier message.' } });
  f.ctx.opcReply.open({star: {key: elKey}, text: 'Earlier message.'});
  const elMic = f.q('.opc-dictation-mic');
  const elBase = c.recorderLine();
  assert.ok(elBase.includes('ElevenLabs'), 'base title itself mentions ElevenLabs');
  assert.equal(elMic.title, elBase + ' · ElevenLabs Scribe');
  f.q('textarea').value = 'trigger repaint 2';
  f.q('textarea').fire('input');
  assert.equal(elMic.title, elBase + ' · ElevenLabs Scribe');
});

test('RA&B -> Send stopped by a block without a draft reopens directly on that empty block pill with did-not-send wording and keeps the drafted pill unread', async () => {
  const M = '<<<NOTE-BLOCK>>>', D = '<<<REPLY-DRAFT>>>';
  const f = page({writerText: [M, '### Retry fix', 'Retry summary.', D, 'The cleaned dictated words are here.', M, '### Pricing', 'Pricing summary.'].join('\n')});
  f.ctx.opcReply.open({star: {key}, text: 'Retry and pricing.'});
  const c = f.ctx.opcComposer.get();
  f.q('textarea').value = 'retry and pricing';
  f.q('textarea').fire('input');
  f.q('.opc-note-ras').click();
  f.q('.opc-reply-rab-whole-short-send').click();
  await c.settled();
  await settle();
  assert.equal(f.state.sends.length, 0, 'nothing sent when a block lacks a draft');
  assert.ok(f.state.notices.some(row => row.text.includes('RA&B → Send stopped') && row.text.includes('did not send')),
    'notice carries both RA&B → Send stopped and did not send');
  f.ctx.opcReply.open({star: {key}, text: 'Retry and pricing.'});
  const box = 'reply:' + key;
  const blocks = c.state().order[box].map(id => c.state().pills[id]).filter(p => p.role === 'block');
  assert.equal(blocks.length, 2);
  assert.equal(c.state().shown[box], blocks[1].id, 'reopening lands directly on the empty block pill, not the instruction or drafted block');
  assert.equal(f.q('textarea').value, '');
  assert.equal(blocks[0].meta.unread, true, 'the untouched drafted pill stays unread (✎)');
  assert.match(f.q('.opc-note-status').textContent, /did not send/);
  f.q('textarea').value = 'Leave pricing as is.';
  f.q('textarea').fire('input');
  f.q('.opc-note-save').click();
  await c.settled();
  assert.equal(f.state.sends.length, 1, 'typing into the reopened empty block and clicking Send sends without triggering a second writer');
  assert.ok(f.state.sends[0].includes('Leave pricing as is.'));
});

test('Reply RA&B menu clamps horizontally and vertically on narrow viewports, keeps opc-reply-tick-words, and enforces 44px phone sheet RA&B buttons', () => {
  const f = page();
  f.ctx.innerWidth = 390;
  f.ctx.visualViewport = { offsetLeft: 0, width: 390, height: 360, addEventListener() {}, removeEventListener() {} };
  f.ctx.opcReply.configure({ sheet: true });
  f.ctx.opcReply.open({ star: { key }, text: 'Narrow phone reply.' });
  const panel = f.q('.opc-note-panel'), chain = f.q('.opc-note-ras'), menu = f.q('.opc-note-ras-menu');
  panel.getBoundingClientRect = () => ({ top: 0, left: 0, right: 390, bottom: 360, width: 390, height: 360 });
  chain.getBoundingClientRect = () => ({ top: 314, left: 167, right: 222, bottom: 354, width: 55, height: 40 });
  menu.getBoundingClientRect = () => ({ top: 100, left: -58, right: 222, bottom: 308, width: 280, height: 208 });
  chain.click();
  assert.equal(menu.hidden, false);
  assert.equal(menu.style.maxHeight, '300px', 'RA&B menu caps maxHeight inside the panel above the button');
  assert.equal(menu.style.transform, 'translateX(66px)', 'RA&B menu shifts right to stay >= 8px from viewport left edge');
  assert.ok(f.q('.opc-reply-tick-words'), 'goes-with-Send label keeps .opc-reply-tick-words for phone strip hiding');
  const css = read('reply.css');
  assert.match(css, /\.opc-note-editor\[data-layout="sheet"\]\s+\.opc-reply-rab-row\s*>\s*\.opc-note-button\s*\{[^}]*min-height:\s*44px[^}]*min-width:\s*44px/);
  f.ctx.opcReply.close();
});

test('Reply pill strip buttons and goes-with-Send checkbox call preventDefault on pointerdown so tapping a pill never drops keyboard focus', () => {
  const f = page();
  f.ctx.opcReply.configure({ sheet: false });
  f.ctx.opcReply.open({ star: { key }, text: 'Keep focus on pill tap.' });
  const strip = f.q('.opc-reply-pills'), chip = strip.querySelector('.dr-pick'), tickRow = f.q('.opc-reply-tick');
  let chipPrevented = false, tickPrevented = false;
  strip.fire('pointerdown', { target: chip, preventDefault() { chipPrevented = true; } });
  tickRow.fire('pointerdown', { target: tickRow, preventDefault() { tickPrevented = true; } });
  assert.equal(chipPrevented, true, 'pill button pointerdown prevents textarea blur');
  assert.equal(tickPrevented, true, 'tickRow pointerdown prevents textarea blur');
  f.ctx.opcReply.close();
});
