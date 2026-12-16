// The ⋯ menu under the dictation box and its two shortcuts, through the actual app.js (offline VM; inert provider stream
// and /api/send): ⋯ opens and closes as RA&S's menu does (one of the two at a time), 📄 Paste MD hands the box to
// paste-markdown.js, Ctrl+M opens the Teams break for the box from anywhere on the page, and Ctrl+Alt+Shift+R is RA&S's
// "Refine, then Send" exactly as its menu item (not Alt+Shift+R, which a Chrome extension can hold before the page). The
// real menu, clipboard and converter run in paste-markdown.html.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { pane } = require('./pane-fixture.cjs');

function fixture({ modules = true } = {}) {
  const f = pane({ response: { schemaVersion: 1, text: 'Cleaned whole.' } });
  f.api.state.ocManagerTarget = { backend: 'opencode', sessionId: 'ses_offline', witness: 'w-offline', title: 'Offline Manager', agent: 'manager' };
  f.plainContext('ses_offline', '[USER]\nEarlier.');
  // The page's modules, as stand-ins that record what the page asks of them.
  f.pasted = []; f.teams = [];
  if (modules) {
    f.ctx.opcPasteMarkdown = { paste: (box, options) => { f.pasted.push({ box, options }); return Promise.resolve(true); } };
    f.ctx.opcTeamsBreak = { open: box => { f.teams.push(box); } };
  }
  const listeners = [];
  f.ctx.document.addEventListener = (type, fn) => listeners.push({ type, fn });
  f.fire = (type, event) => {
    const e = { defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, target: { closest: () => null }, ...event };
    for (const l of listeners) if (l.type === type) l.fn(e);
    return e;
  };
  f.el('ras-menu').hidden = true; f.el('more-menu').hidden = true;  // as index.html has them
  f.api.wire();
  return f;
}
const key = (f, k, mods = {}) => f.fire('keydown', { key: k, ctrlKey: false, altKey: false, shiftKey: false, metaKey: false, ...mods });
const sends = f => f.requests.filter(([url]) => url === '/api/send').map(([, body]) => body);
const calls = f => f.requests.filter(([url]) => url === '/api/note-writer' || url.startsWith('https://'));
const moreOpen = f => f.el('more-menu').hidden === false;
const rasOpen = f => f.el('ras-menu').hidden === false;
const settle = () => new Promise(setImmediate);

test('index.html: ⋯ after RA&S holds Paste MD, Teams break, last sent, originals and Interrupt; the strip keeps none of them', () => {
  const html = fs.readFileSync(path.join(__dirname, '../static/index.html'), 'utf8');
  const strip = /<section class="row buttons">([\s\S]*?)<\/section>/.exec(html)[1];
  assert.match(strip, /<\/span><\/span>\s*<!--[\s\S]*?-->\s*<span id="more-slot"><button id="more-btn"[^>]*aria-haspopup="menu"[^>]*aria-controls="more-menu"[^>]*>⋯<\/button>/);
  const menu = /<span id="more-menu" role="menu"[^>]*hidden>([\s\S]*?)<\/span><\/span>/.exec(strip)[1];
  assert.deepEqual([...menu.matchAll(/<button id="([^"]+)" type="button" role="menuitem"/g)].map(m => m[1]),
    ['paste-md-btn', 'teams-break-btn', 'restore-btn', 'recovery-btn', 'claude-interrupt-now']);
  assert.match(menu, /id="teams-break-btn"[^>]*data-teams-break-for="transcript"[^>]*Ctrl\+M anywhere on this pane/);
  assert.match(menu, /id="claude-interrupt-now"[^>]*hidden/);
  assert.match(strip, /<button id="ras-refine"[^>]*title="[^"]*· Ctrl\+Alt\+Shift\+R"[^>]*>Refine, then Send<small>[^<]*· Ctrl\+Alt\+Shift\+R<\/small>/);
  assert.match(html, /&#10;Ctrl\+Alt\+Shift\+R = ✨📤 Refine, then Send&#10;/);
  assert.doesNotMatch(html, /[^+]Alt\+Shift\+R/, 'nothing names the extension-held Alt+Shift+R any more');
  assert.ok(html.indexOf('<script src="paste-markdown.js">') < html.indexOf('<script src="app.js">'));
});

test('⋯ opens and closes as RA&S does: ⋯ again, a press outside, Escape; a press inside keeps it; one menu at a time', () => {
  const f = fixture();
  f.el('more-btn').onclick(); assert.equal(moreOpen(f), true);
  f.el('more-btn').onclick(); assert.equal(moreOpen(f), false);
  f.el('more-btn').onclick(); f.fire('pointerdown', { target: { closest: sel => sel.includes('#more-menu') ? {} : null } }); assert.equal(moreOpen(f), true);
  f.fire('pointerdown', { target: { closest: () => null } }); assert.equal(moreOpen(f), false);
  f.el('more-btn').onclick(); key(f, 'Escape'); assert.equal(moreOpen(f), false);
  f.el('more-btn').onclick(); f.el('refine-send-btn').onclick();
  assert.equal(rasOpen(f), true); assert.equal(moreOpen(f), false);
  f.el('more-btn').onclick(); assert.equal(moreOpen(f), true); assert.equal(rasOpen(f), false);
  f.el('more-menu').onclick();  // a choice (the menu's capture listener): closes it
  assert.equal(moreOpen(f), false); assert.equal(calls(f).length, 0); assert.equal(sends(f).length, 0);
});

test('📄 Paste MD hands the box and the page status to paste-markdown.js; without the module it says so', async () => {
  const f = fixture();
  await f.el('paste-md-btn').onclick();
  assert.equal(f.pasted.length, 1); assert.equal(f.pasted[0].box, f.box); assert.equal(typeof f.pasted[0].options.status, 'function');
  f.pasted[0].options.status('📄 Pasted as Markdown · 3 lines', 'ok');
  assert.equal(f.el('status').textContent, '📄 Pasted as Markdown · 3 lines');
  const bare = fixture({ modules: false });
  bare.el('paste-md-btn').onclick();
  assert.match(bare.el('status').textContent, /Paste MD is unavailable/);
});

test('Ctrl+M anywhere on the page opens the Teams break for the box; never twice, under a Reply or Note window, or with Shift/Alt', () => {
  const f = fixture();
  f.el('more-btn').onclick();
  const e = key(f, 'm', { ctrlKey: true });
  assert.equal(e.defaultPrevented, true); assert.deepEqual(f.teams, [f.box]); assert.equal(moreOpen(f), false);
  key(f, 'M', { ctrlKey: true }); assert.equal(f.teams.length, 2);
  f.fire('keydown', { key: 'm', ctrlKey: true, defaultPrevented: true });  // the box's own Ctrl+M (teams-break.js) already opened it
  key(f, 'm', { ctrlKey: true, shiftKey: true }); key(f, 'm', { ctrlKey: true, altKey: true }); key(f, 'm');
  assert.equal(f.teams.length, 2);
  f.ctx.opcReply = { isOpen: () => true, shortcut() {} };
  key(f, 'm', { ctrlKey: true }); assert.equal(f.teams.length, 2);
  f.ctx.opcReply = { isOpen: () => false }; f.ctx.opcNoteEditor = { isOpen: () => true };
  key(f, 'm', { ctrlKey: true }); assert.equal(f.teams.length, 2);
  f.ctx.opcNoteEditor = { isOpen: () => false };
  key(f, 'm', { ctrlKey: true }); assert.equal(f.teams.length, 3);
});

const RAS = { ctrlKey: true, altKey: true, shiftKey: true };
test('Ctrl+Alt+Shift+R is Refine, then Send: one Refine, then the refined box sent once, as the menu item does', async () => {
  for (const mods of [{ key: 'R', code: 'KeyR' }, { key: 'r', code: 'KeyR' }, { key: '®', code: 'KeyR' }]) {  // Caps Lock; a layout's AltGr character
    const f = fixture(); f.box.value = 'raw dictated words';
    const e = key(f, mods.key, { ...RAS, code: mods.code });
    assert.equal(e.defaultPrevented, true);
    for (let i = 0; i < 20 && !sends(f).length; i++) await settle();
    assert.equal(calls(f).length, 1);
    assert.deepEqual(sends(f).map(body => body.submitted), ['Cleaned whole.']);
  }
});

test('Ctrl+Alt+Shift+R runs nothing while RA&S is unavailable; Alt+R and Alt+Shift+R (Caps Lock\'s R too) are ✨ Refine alone', async () => {
  const f = fixture(); f.box.value = 'held';
  f.el('refine-send-btn').disabled = true;
  key(f, 'R', RAS); await settle();
  assert.equal(calls(f).length, 0); assert.equal(sends(f).length, 0);
  f.el('refine-send-btn').disabled = false;
  for (const [k, mods] of [['r', {}], ['R', {}], ['R', { shiftKey: true }]]) {
    const g = fixture(); g.box.value = 'refine only';
    key(g, k, { altKey: true, ...mods });
    for (let i = 0; i < 20 && g.box.value !== 'Cleaned whole.'; i++) await settle();
    assert.equal(g.box.value, 'Cleaned whole.'); assert.equal(sends(g).length, 0);
  }
  const h = fixture(); h.box.value = 'neither';
  key(h, 'r', { ctrlKey: true, altKey: true }); key(h, 'R', { ...RAS, metaKey: true }); await settle();
  assert.equal(calls(h).length, 0, 'Ctrl+Alt+R and the chord with Meta are nothing');
});

test('with a Reply open its shortcuts are its own: Ctrl+Alt+Shift+R and Alt+Shift+R reach the Reply as its Refine', () => {
  const f = fixture(); const asked = [];
  f.ctx.opcReply = { isOpen: () => true, shortcut: what => asked.push(what) };
  key(f, 'R', RAS); key(f, 'R', { altKey: true, shiftKey: true });
  assert.deepEqual(asked, ['refine', 'refine']); assert.equal(calls(f).length, 0);
});

test('under an Edit Note window (this page\'s or the sessions frame\'s) Ctrl+Alt+Shift+R never refines or sends the box', async () => {
  const f = fixture(); f.box.value = 'covered draft';
  f.ctx.opcNoteEditor = { isOpen: () => true };
  const e = key(f, 'R', RAS); await settle();
  assert.equal(e.defaultPrevented, true); assert.equal(calls(f).length, 0); assert.equal(sends(f).length, 0);
  f.ctx.opcNoteEditor = { isOpen: () => false };
  f.el('claude-sessions-frame').contentWindow = { opcNoteEditor: { isOpen: () => true } };
  key(f, 'R', RAS); await settle();
  assert.equal(calls(f).length, 0); assert.equal(sends(f).length, 0); assert.equal(f.box.value, 'covered draft');
});
