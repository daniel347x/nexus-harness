'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const {webcrypto} = require('node:crypto');
const {element, read} = require('./dictation-scopes-fixture.cjs');

// Executes the exact production mountMainComposer() body from static/m.js over
// the real composer-core, composer, composer-view and dictation modules.
const mSource = read('m.js');
const mountStart = mSource.indexOf('  function mountMainComposer() {');
const mountEnd = mSource.indexOf('  function phoneComposerPorts() {', mountStart);
assert.ok(mountStart > 0 && mountEnd > mountStart, 'mountMainComposer located in static/m.js');
const mountBody = mSource.slice(mountStart, mountEnd);

function mountFixture({sendError = null} = {}) {
  const store = new Map(), notices = [], elements = new Map();
  const doc = {hidden: false, activeElement: null, addEventListener() {}, removeEventListener() {}};
  doc.createElement = tag => element(tag, doc);
  doc.body = element('body', doc);
  const el = id => {
    if (!elements.has(id)) {
      const node = element(id === 'draft' || id === 'original' ? 'textarea' : 'div', doc);
      node.id = id;
      node.after = (...nodes) => { for (const x of nodes) doc.body.append(x); };
      doc.body.append(node);
      elements.set(id, node);
    }
    return elements.get(id);
  };
  const structureText = element('span', doc);
  structureText.className = 'm-structure-text';
  el('structure').append(structureText);
  for (const id of ['draft', 'drafts', 'chips-row', 'mic', 'mic-pause', 'kbd', 'send-cancel', 'structure-undo',
    'structure-now', 'mic-menu', 'mic-finish', 'mic-finish-send', 'mic-cancel', 'original']) el(id);

  let failNext = sendError;
  const ctx = {
    console, crypto: webcrypto, AbortController, DOMException, setTimeout, clearTimeout,
    document: doc,
    localStorage: {getItem: k => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)), removeItem: k => store.delete(k)},
    addEventListener() {}, removeEventListener() {},
    $: el,
    element(tag, text, cls) { const n = element(tag, doc); n.after = (...nodes) => { for (const x of nodes) doc.body.append(x); }; if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; },
    fitDraft() {},
    mainPill: () => ctx.composer.state().shown.main,
    notice(message, error) { notices.push({message, error: !!error}); },
    sendCue: null,
    state: {target: {executionId: 'cc-fixture'}},
    renderComposerSend() {},
    syncRefine() {},
  };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(['refine-core.js', 'structure-pass.js', 'dictation.js', 'composer-core.js', 'composer.js', 'composer-view.js'].map(read).join('\n;\n'), ctx);
  ctx.composer = ctx.opcComposer.create({
    window: ctx,
    storage: ctx.localStorage,
    notice: ctx.notice,
    adapters: {
      main: {
        capture: () => ({executionId: 'cc-fixture', title: 'Manager A'}),
        async send(context) {
          if (failNext) { const err = failNext; failNext = null; throw new Error(err); }
          return {acknowledged: true, sendId: context.sendId};
        },
      },
    },
  });
  vm.runInContext(mountBody + '\nmountMainComposer();', ctx);
  return {ctx, el, structureText, notices, c: ctx.composer, setFail(err) { failNext = err; }};
}

test('a failed main Send keeps #m-structure visible with its Not sent reason even after beginSend advances to a fresh empty pill', async () => {
  const f = mountFixture({sendError: 'scheduled request serialization failure'});
  const firstId = f.c.state().shown.main;
  f.c.type(firstId, 'Exact serialized words.');
  f.c.send(firstId);
  await f.c.settled();

  const s = f.c.state();
  assert.notEqual(s.shown.main, firstId, 'beginSend advanced main to a fresh writing pill');
  assert.equal(s.pills[firstId].phase, 'failed');
  assert.equal(f.el('structure').hidden, false, '#m-structure must stay visible while a failed main pill remains');
  assert.match(f.structureText.textContent, /Not sent/, '#m-structure text surfaces the failed pill reason');
  assert.match(f.structureText.textContent, /scheduled request serialization failure/);
  assert.match(f.structureText.textContent, /Kept in the yellow pill/);

  // Selecting the failed pill shows its direct status; explicit retry ACK clears it and hides #m-structure.
  f.c.tapPill(firstId);
  assert.equal(f.el('structure').hidden, false);
  assert.match(f.structureText.textContent, /^! Not sent: scheduled request serialization failure$/);
  f.c.send(firstId);
  await f.c.settled();
  assert.equal(f.c.state().pills[firstId], undefined);
  assert.equal(f.el('structure').hidden, true, '#m-structure hides again once no pill is waiting, working or failed');
});
