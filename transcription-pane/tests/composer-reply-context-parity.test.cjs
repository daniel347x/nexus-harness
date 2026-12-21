const test = require('node:test');
const assert = require('node:assert/strict');
const {page, settle} = require('./dictation-scopes-fixture.cjs');

const key = 'item:claude:sess1@reply-context-parity';
const BOX = 'reply:' + key;
function open(options = {}) {
  const f = page(options);
  f.ctx.opcReply.open({star: {key, ref: 'r.context'}, who: 'assistant', text: 'The source turn.'});
  return {...f, core: f.ctx.opcComposer.get()};
}
function input(f, text) {const box = f.q('textarea'); box.value = text; box.fire('input'); return box;}

test('Reply selected-passage manual Refine (Alt+R) keeps exact surrounding text and applies only that passage with the whole original as Undo', async () => {
  const f = open({refineText: 'CHOSEN'});
  const original = 'Before SELECTED after\n\n---\n\nTail words.';
  const box = input(f, original), start = original.indexOf('SELECTED');
  box.focus(); box.setSelectionRange(start, start + 8);
  f.ctx.opcReply.shortcut('refine');
  await f.core.settled();
  const request = f.ctx.opcReply.request();
  assert.equal(request.transcription, 'SELECTED');
  assert.equal(request.draftBefore, 'Before ');
  assert.equal(request.draftAfter, ' after\n\n---\n\nTail words.');
  assert.equal(box.value, original.replace('SELECTED', 'CHOSEN'));
  assert.equal(box.selectionStart, start, 'the replaced passage stays selected over the answer');
  assert.equal(box.selectionEnd, start + 'CHOSEN'.length);
  const pill = f.core.state().pills[f.core.state().shown[BOX]];
  assert.equal(pill.undo, original);
  assert.equal(f.state.sends.length, 0);
});

test('Reply direct c.refine on a selected passage uses the same passage contract', async () => {
  const f = open({refineText: 'SECOND'});
  const box = input(f, 'Alpha BETA gamma');
  const shown = f.core.state().shown[BOX];
  f.core.refine(shown, {selectionStart: 6, selectionEnd: 10});
  await f.core.settled();
  const request = f.ctx.opcReply.request();
  assert.equal(request.transcription, 'BETA');
  assert.equal(request.draftBefore, 'Alpha ');
  assert.equal(request.draftAfter, ' gamma');
  assert.equal(box.value, 'Alpha SECOND gamma');
  assert.equal(f.core.state().pills[shown].undo, 'Alpha BETA gamma');
  assert.equal(f.state.sends.length, 0);
});

test('Reply keeps the existing pre-click thinking disclosures on the new Two-Box control without disabling work', () => {
  const f = open(), settings = f.ctx.opcRefineSettings();
  input(f, 'Keep these words.');
  const mic = f.q('.opc-dictation-mic'), save = f.q('.opc-note-save');
  // The obsolete writer-only max preference never overrides Refine thinking: xhigh is the first costly level.
  f.ctx.opcRefineSettings = () => ({...settings, thinking: 'xhigh'});
  f.ctx.localStorage.setItem('refine_note_writer_thinking', 'max');
  f.q('textarea').fire('input');
  assert.equal(mic.dataset.refineWarning, 'orange');
  assert.equal(save.dataset.refineWarning, undefined, 'Send carries no thinking reminder');
  assert.equal(mic.disabled, false);
  assert.equal(save.disabled, false);
  f.ctx.opcRefineSettings = () => ({...settings, thinking: 'max'});
  f.q('textarea').fire('input');
  assert.equal(mic.dataset.refineWarning, 'red');
  f.ctx.opcRefineSettings = () => ({...settings, thinking: 'medium'});
  f.ctx.localStorage.setItem('refine_note_writer_thinking', 'medium');
  f.q('textarea').fire('input');
  assert.equal(mic.dataset.refineWarning, undefined);
  assert.equal(save.disabled, false);
});

test('Reply completion discloses measured cache counts on the refine and planner paths and accounts for the provider call once', async () => {
  let releaseStructure;
  const f = open({beforeStructure: () => new Promise(resolve => {releaseStructure = resolve;})});
  const paid = [], originalFetch = f.ctx.fetch;
  f.ctx.opcRefineTotal = {add: cost => paid.push(cost)};
  f.ctx.fetch = async (url, init) => {
    const response = await originalFetch(url, init);
    if (String(url).startsWith('/api/note-writer')) {
      const body = await response.json();
      return {ok: true, status: 200, json: async () => ({...body,
        usage: {input_tokens: 100, output_tokens: 20, cache_read_input_tokens: 900, cache_creation_input_tokens: 0}})};
    }
    return response;
  };
  const box = input(f, 'raw billed words');
  box.setSelectionRange(0, 0);
  f.ctx.opcReply.shortcut('refine');
  await settle(300);
  assert.equal(paid.length, 0, 'a Max subscription call invents no API charge');
  assert.equal(box.value, 'The cleaned dictated words are here.');
  const refineStatus = f.q('.opc-note-status').textContent;
  assert.match(refineStatus, /Refined the whole text/);
  assert.match(refineStatus, /· cache: read 900 · wrote 0\./);
  assert.doesNotMatch(refineStatus, /~\$|last: \$/);
  assert.equal(f.state.sends.length, 0);
  releaseStructure();
  await f.core.settled();
  const planStatus = f.q('.opc-note-status').textContent;
  assert.match(planStatus, /^Planned 1 pill in \d+ s · cache: read 900 · wrote 0\.$/);
  assert.equal(paid.length, 0);
  assert.equal(f.state.sends.length, 0);
  assert.equal(box.value, 'The cleaned dictated words are here.');
});

test('Reply planner preserves its in-flight and completion disclosures without acknowledging Send', async () => {
  let release;
  const f = open({beforePlan: () => new Promise(resolve => {release = resolve;})});
  input(f, 'Exact captured words.');
  await f.advance(1600);
  await settle(300);
  assert.equal(f.state.plans.length, 1);
  const inFlight = f.q('.opc-note-status').textContent;
  assert.match(inFlight, /^Planning topic pills… /);
  assert.match(inFlight, /conversation/);
  assert.equal(f.state.sends.length, 0);
  const pill = f.core.state().pills[f.core.state().shown[BOX]];
  assert.equal(pill.text, 'Exact captured words.');
  release();
  await f.core.settled();
  assert.match(f.q('.opc-note-status').textContent, /^Planned 1 pill in \d+ s/);
  assert.equal(f.state.sends.length, 0);
  assert.equal(f.core.state().pills[pill.id].text, 'Exact captured words.');
  assert.equal(f.ctx.opcReply.waiting(key), true);
});

test('Reply Undo and Redo remain correctly labelled swaps of the one core text, not another words owner', async () => {
  const f = open({refineText: 'Clean words.'});
  const box = input(f, 'raw words');
  box.setSelectionRange(0, 0);
  f.ctx.opcReply.shortcut('refine');
  await f.core.settled();
  assert.equal(box.value, 'Clean words.');
  f.q('.opc-note-undo').click();
  assert.equal(box.value, 'raw words');
  assert.equal(f.q('.opc-note-undo').textContent, 'Redo');
  f.q('.opc-note-undo').click();
  assert.equal(box.value, 'Clean words.');
  assert.equal(f.q('.opc-note-undo').textContent, 'Undo');
  const boxPills = Object.values(f.core.state().pills).filter(p => p.box === BOX);
  assert.equal(boxPills.length, 1, 'the box still has exactly one speaking pill');
  assert.equal(f.q('textarea').value, 'Clean words.');
  assert.equal(f.state.sends.length, 0);
});

test('Reply direct Delete follows only its shown pill and refuses to delete a Sending pill', async () => {
  let release;
  const f = open({beforeSend: () => new Promise(resolve => {release = resolve;})});
  input(f, 'Send these exact words.');
  await f.advance(1600);
  await f.core.settled();
  assert.equal(f.q('.opc-note-save').textContent, 'Send · 1');
  f.q('.opc-note-save').click();
  await settle(300);
  const sent = Object.values(f.core.state().pills).find(p => p.box === BOX);
  assert.equal(sent.phase, 'sending');
  assert.ok(sent.sendId);
  const refused = f.core.delete(sent.id);
  assert.match(refused.refused, /cancel its Send first/);
  assert.equal(f.core.state().pills[sent.id].text, 'Send these exact words.');
  // Reopening while the Send is on its way shows a fresh empty pill; Delete acts only on that shown pill.
  f.ctx.opcReply.open({star: {key, ref: 'r.context'}, who: 'assistant', text: 'The source turn.'});
  const fresh = f.core.state().shown[BOX];
  assert.notEqual(fresh, sent.id);
  assert.equal(f.core.state().pills[fresh].text, '');
  assert.equal(f.q('.opc-reply-delete').disabled, false);
  f.q('.opc-reply-delete').click();
  assert.equal(f.core.state().pills[sent.id].text, 'Send these exact words.', 'the Sending pill is untouched');
  assert.equal(f.core.state().pills[sent.id].phase, 'sending');
  assert.equal(f.core.state().order[BOX].includes(fresh), false);
  assert.equal(f.core.state().bin, fresh, 'only the shown fresh pill was deleted');
  assert.equal(f.core.state().pills[fresh].text, '');
  assert.equal(f.core.state().shown[BOX], sent.id, 'the box falls back to the remaining Sending pill');
  assert.equal(f.q('.opc-reply-delete').disabled, true, 'Delete stays disabled while the shown pill is Sending');
  assert.equal(f.q('.opc-note-save').disabled, true);
  release({acknowledged: true});
  await f.core.settled();
  assert.equal(f.core.state().pills[sent.id], undefined, 'acknowledged Send removes only its own pill');
  assert.equal(f.state.sends.length, 1);
  assert.equal(f.core.state().bin, fresh, 'the acknowledged Send never touches the deleted draft in the bin');
  assert.equal(f.ctx.opcReply.waiting(key), false);
});
