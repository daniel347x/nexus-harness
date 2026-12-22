// Desktop RA&S through the actual app.js (offline VM; inert note-writer reply and /api/send): a click on RA&S opens its two
// choices; Refine, then Send refines the selection or everything, After ---, then Send the selection, else the text after
// the last break line, else everything; only an applied result goes on to the ordinary send() of the whole box. The phone's
// RA&S is the refine-and-send browser suite.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { pane } = require('./pane-fixture.cjs');

function fixture(response = { schemaVersion: 1, text: 'Cleaned whole.' }) {
  const f = pane({ response });
  f.api.state.ocManagerTarget = { backend: 'opencode', sessionId: 'ses_offline', witness: 'w-offline', title: 'Offline Manager', agent: 'manager' };
  f.plainContext('ses_offline', '[USER]\nEarlier.');
  // The page's document listeners (a tap outside RA&S's menu, Escape), kept so a test can fire them.
  const listeners = [];
  f.ctx.document.addEventListener = (type, fn) => listeners.push({ type, fn });
  f.fire = (type, event) => { for (const l of listeners) if (l.type === type) l.fn({ preventDefault() {}, ...event }); };
  f.el('ras-menu').hidden = true;  // as index.html has it
  f.api.wire();
  return f;
}
const sends = f => f.requests.filter(([url]) => url === '/api/send').map(([, body]) => body);
const calls = f => f.requests.filter(([url]) => url === '/api/note-writer' || url.startsWith('https://'));
// RA&S, then one of its choices ('refine' or 'break'), through the actual handlers wire() set.
const press = (f, passage = 'refine') => { f.el('refine-send-btn').onclick(); return f.el(passage === 'break' ? 'ras-break' : 'ras-refine').onclick(); };
const menuOpen = f => f.el('ras-menu').hidden === false;
const statusText = f => f.el('status').textContent;
// The provider call, with something happening while it is out (the box edited, a cancel, the target changed).
function during(f, act) {
  const fetch = f.ctx.fetch;
  f.ctx.fetch = async (url, options) => { if (url === '/api/note-writer' || url.startsWith('https://')) await act(); return fetch(url, options); };
}

test('RA&S sits beside 📤 Send, a menu button over its two choices', () => {
  const html = fs.readFileSync(path.join(__dirname, '../static/index.html'), 'utf8');
  assert.match(html, /<button id="send-btn" class="btn btn-send">📤 Send<\/button>\s*<span id="ras-slot"><button id="refine-send-btn" class="btn btn-send" aria-haspopup="menu" aria-expanded="false" aria-controls="ras-menu" aria-label="Refine or After ---, then Send" title="Refine or After ---, then Send[^"]*">✨📤 RA&amp;S<\/button>/);
  assert.match(html, /<span id="ras-menu" role="menu" aria-label="Refine or After ---, then Send" hidden>\s*<button id="ras-refine"[^>]*>Refine, then Send<small>[^<]+<\/small><\/button>\s*<button id="ras-break"[^>]*>After ---, then Send<small>[^<]+<\/small><\/button>\s*<\/span><\/span>/);
  const f = fixture();
  for (const id of ['refine-send-btn', 'ras-refine', 'ras-break']) assert.equal(typeof f.el(id).onclick, 'function');
});

test('a click on RA&S opens its choices and runs nothing; RA&S again, a click outside or Escape closes them', async () => {
  const f = fixture(); f.box.value = 'raw words';
  f.el('refine-send-btn').onclick(); await new Promise(setImmediate);
  assert.equal(menuOpen(f), true); assert.equal(calls(f).length, 0); assert.equal(sends(f).length, 0); assert.equal(f.box.value, 'raw words');
  f.el('refine-send-btn').onclick(); assert.equal(menuOpen(f), false);
  f.el('refine-send-btn').onclick(); f.fire('pointerdown', { target: { closest: () => null } }); assert.equal(menuOpen(f), false);
  f.el('refine-send-btn').onclick(); f.fire('pointerdown', { target: { closest: sel => sel.includes('#ras-menu') ? {} : null } }); assert.equal(menuOpen(f), true);
  f.fire('keydown', { key: 'Escape' }); assert.equal(menuOpen(f), false);
  assert.equal(calls(f).length, 0); assert.equal(sends(f).length, 0);
});

test('Refine, then Send refines everything, then sends exactly the refined box once', async () => {
  const f = fixture(); f.box.value = 'raw dictated words';
  await press(f);
  assert.equal(calls(f).length, 1);
  assert.deepEqual(sends(f).map(body => body.submitted), ['Cleaned whole.']);
  assert.equal(f.api.state.refineAbort, null); assert.equal(f.api.state.sending, false);
});

test('Emergency Send marks one message: Refine alone keeps it, Refine, then Send and Send each use it up', async () => {
  const f = fixture(), choice = { checked: true, dispatchEvent() {} }, module = { exports: {} };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../static/away-mode.js'), 'utf8'), { module, Event });
  f.ctx.document.querySelector = selector => selector === '[data-away-emergency]' ? choice : null;
  f.ctx.OCAwayMode = module.exports;
  const later = async text => { f.box.value = text; await f.el('send-btn').onclick(); };
  f.box.value = 'raw dictated words';
  await f.api.refine();
  assert.equal(choice.checked, true, 'Refine alone sends nothing');
  let whileRefining;
  during(f, () => { whileRefining = choice.checked; });
  await press(f);
  assert.equal(whileRefining, false, 'off at the press, before its Refine answers');
  await later('the next message');
  choice.checked = true;
  await later('marked again');
  await later('and ordinary again');
  assert.deepEqual(sends(f).map(body => body.emergency), [true, false, true, false]);
  assert.equal(choice.checked, false);
});

test('a selection is refined alone and the whole box is sent, by either choice', async () => {
  for (const passage of ['refine', 'break']) {
    const f = fixture({ schemaVersion: 1, text: 'Cleaned middle.' });
    f.box.value = 'Keep this. RAW MIDDLE. Keep that.\n\n---\n\ntail'; f.box.setSelectionRange(11, 22);
    await press(f, passage);
    assert.deepEqual(sends(f).map(body => body.submitted), ['Keep this. Cleaned middle. Keep that.\n\n---\n\ntail']);
  }
});

test('After ---, then Send refines only the text after the last break line and sends the whole box once', async () => {
  const f = fixture({ schemaVersion: 1, text: 'Cleaned tail.' });
  f.box.value = 'Part one, done.\n---\n...\n\nraw tail words\n```\n---\n```\n';
  await press(f, 'break');
  assert.equal(calls(f).length, 1); assert.equal(menuOpen(f), false);
  // Only the tail went as the passage: the fenced --- did not count, and everything above was draft-before context.
  const user = JSON.stringify(calls(f)[0][1]);
  assert.match(user, /raw tail words/); assert.match(user, /Part one, done\./);
  assert.deepEqual(sends(f).map(body => body.submitted), ['Part one, done.\n---\n...\n\nCleaned tail.']);  // Send trims, as ever
});

test('After ---, then Send with no --- refines the whole box; Refine, then Send refines the whole box even with one', async () => {
  const none = fixture(); none.box.value = 'no break here';
  await press(none, 'break');
  assert.deepEqual(sends(none).map(body => body.submitted), ['Cleaned whole.']);
  const whole = fixture(); whole.box.value = 'Part one.\n\n---\n\npart two';
  await press(whole, 'refine');
  assert.deepEqual(sends(whole).map(body => body.submitted), ['Cleaned whole.']);
});

test('nothing after the last break: After ---, then Send refuses before any call and sends nothing', async () => {
  const f = fixture(); f.box.value = 'Above.\n\n…\n\n';
  await press(f, 'break');
  assert.equal(calls(f).length, 0); assert.equal(sends(f).length, 0); assert.equal(f.box.value, 'Above.\n\n…\n\n');
  assert.equal(statusText(f), 'nothing after the last break line (---, ... or …) · Refine & Send: nothing sent');
});

test('a choice runs nothing while RA&S is unavailable (Send’s hold), and closes the menu', async () => {
  const f = fixture(); f.box.value = 'held';
  f.el('refine-send-btn').onclick(); f.el('refine-send-btn').disabled = true;
  await f.el('ras-break').onclick();
  assert.equal(menuOpen(f), false); assert.equal(calls(f).length, 0); assert.equal(sends(f).length, 0);
});

test('a click on RA&S while a Refine runs cancels it, as before, and opens no menu', async () => {
  const f = fixture(); f.box.value = 'Cancel me';
  during(f, () => f.el('refine-send-btn').onclick());
  await press(f, 'break');
  assert.equal(sends(f).length, 0); assert.equal(f.box.value, 'Cancel me'); assert.equal(menuOpen(f), false);
  assert.equal(statusText(f), 'refine canceled · Refine & Send: nothing sent');
});

test('a failed Refine sends nothing, keeps the text and says so', async () => {
  const f = fixture({ schemaVersion: 1, error: 'fixture provider down' }); f.box.value = 'Fail me';
  await press(f);
  assert.equal(sends(f).length, 0); assert.equal(f.box.value, 'Fail me');
  assert.match(statusText(f), /^refine failed: .* · Refine & Send: nothing sent$/);
});

test('a cancel during Refine sends nothing', async () => {
  const f = fixture(); f.box.value = 'Cancel me';
  during(f, () => vm.runInContext('refine()', f.ctx));  // Cancel (or Alt+R) while it runs: the same re-entry
  await press(f);
  assert.equal(sends(f).length, 0); assert.equal(f.box.value, 'Cancel me');
  assert.equal(statusText(f), 'refine canceled · Refine & Send: nothing sent');
});

test('the text edited during Refine: nothing applied, nothing sent', async () => {
  const f = fixture(); f.box.value = 'Before Wispr';
  during(f, () => { f.box.value = 'Before Wispr, and words typed meanwhile'; });
  await press(f);
  assert.equal(sends(f).length, 0); assert.equal(f.box.value, 'Before Wispr, and words typed meanwhile');
  assert.match(statusText(f), /^input changed meanwhile: .* · Refine & Send: nothing sent$/);
});

test('the target changing during Refine sends nothing', async () => {
  const f = fixture(); f.box.value = 'Switch target';
  during(f, () => vm.runInContext('invalidateTarget()', f.ctx));
  await press(f);
  assert.equal(sends(f).length, 0); assert.equal(f.box.value, 'Switch target');
  assert.match(statusText(f), /Refine & Send: nothing sent$/);
});

test('Refine alone and Send alone are unchanged: no Send after Refine, no Refine before Send', async () => {
  const f = fixture(); f.box.value = 'refine only';
  await f.el('refine-btn').onclick();
  assert.equal(f.box.value, 'Cleaned whole.'); assert.equal(sends(f).length, 0);
  assert.doesNotMatch(statusText(f), /nothing sent/);
  f.requests.length = 0; f.box.value = 'send as typed';
  await f.el('send-btn').onclick();
  assert.deepEqual(sends(f).map(body => body.submitted), ['send as typed']); assert.equal(calls(f).length, 0);
});

test('the button follows Send: unavailable whenever Send is', () => {
  const f = fixture();
  for (const sending of [true, false]) {
    f.api.state.sending = sending; f.api.renderTarget();
    assert.equal(f.el('refine-send-btn').disabled, f.el('send-btn').disabled);
    assert.equal(f.el('send-btn').disabled, sending);
  }
});
