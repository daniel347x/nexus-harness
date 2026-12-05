const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {page, element} = require('./dictation-scopes-fixture.cjs');
const H = require('./conversation-harness.cjs');

// Execute the real browser actor and scenario functions over actual note/core
// modules. The inert frame loader supplies a document, not another composer.
function recoveryPage() {
  const made = [], doc = {};
  function documentFor(f, neutralChildren = false) {
    const d = f ? f.document : {body: null};
    const create = tag => {
      if (tag === 'iframe') {
        const frame = element(tag, d);
        if (neutralChildren) {
          frame.contentDocument = documentFor(null);
          frame.contentWindow = frame.contentDocument.defaultView;
          frame.ready = () => { frame.contentDocument.body.dataset.composerNoteFrame = 'ready'; frame.fire('load'); };
          return frame;
        }
        const child = page();
        made.push(child);
        child.ctx.parent = d.defaultView;
        child.ctx.Response = Response;
        child.ctx.Event = class { constructor(type) { this.type = type; } };
        const listeners = new Map();
        child.ctx.addEventListener = (name, fn) => {
          if (!listeners.has(name)) listeners.set(name, new Set());
          listeners.get(name).add(fn);
        };
        child.ctx.removeEventListener = (name, fn) => listeners.get(name)?.delete(fn);
        child.ctx.dispatchEvent = event => { for (const fn of listeners.get(event.type) || []) fn(event); };
        frame.contentWindow = child.ctx;
        frame.contentDocument = documentFor(child);
        frame.ready = () => { frame.contentDocument.body.dataset.composerNoteFrame = 'ready'; frame.fire('load'); };
        return frame;
      }
      const n = element(tag, d);
      n.dispatchEvent = event => n.fire(event.type);
      return n;
    };
    d.createElement = create;
    d.defaultView = f?.ctx || {};
    if (!d.body) d.body = element('body', d);
    const append = d.body.append.bind(d.body);
    d.body.append = (...nodes) => {
      append(...nodes);
      for (const node of nodes) queueMicrotask(() => {
        if (node.tagName === 'IFRAME') node.ready();
        // page() has loaded the real modules; this seam only releases the
        // browser actor's script load promises in their original order.
        if (node.tagName === 'SCRIPT') node.onload();
      });
    };
    return d;
  }
  Object.assign(doc, documentFor(null, true));
  const ctx = {document: doc, URL, location: {href: 'http://127.0.0.1:18001/transcription-pane/tests/note-editor.html'}};
  vm.createContext(ctx);
  const source = fs.readFileSync(path.join(__dirname, 'composer-note-browser.js'), 'utf8');
  vm.runInContext(source.replace('globalThis.runComposerNoteRecovery = runComposerNoteRecovery;',
    'globalThis.noteActorForTest = actor; globalThis.runComposerNoteRecovery = runComposerNoteRecovery;'), ctx);
  return {ctx, made};
}

test('the note actor frame ignores its initial blank load and resolves only for the intended marked srcdoc', async () => {
  let frame, load;
  const ctx = {};
  vm.createContext(ctx);
  const source = fs.readFileSync(path.join(__dirname, 'composer-note-browser.js'), 'utf8');
  vm.runInContext(source.replace('globalThis.runComposerNoteRecovery = runComposerNoteRecovery;',
    'globalThis.noteFrameForTest = loadedFrame; globalThis.runComposerNoteRecovery = runComposerNoteRecovery;'), ctx);
  const doc = {createElement() {
    frame = {contentDocument: {body: {dataset: {}}},
      addEventListener(name, fn) { assert.equal(name, 'load'); load = fn; },
      removeEventListener(name, fn) { assert.equal(name, 'load'); assert.equal(fn, load); load = null; }};
    return frame;
  }};
  const parent = {ownerDocument: doc, append() {}};
  let settled = false;
  const waiting = ctx.noteFrameForTest(parent).then(value => { settled = true; return value; });
  load(); await Promise.resolve(); await Promise.resolve();
  assert.equal(settled, false, 'The initial about:blank document is not the intended actor document');
  assert.ok(load, 'The existing load listener remains until srcdoc arrives');
  frame.contentDocument = {body: {dataset: {composerNoteFrame: 'ready'}}};
  load();
  assert.equal(await waiting, frame);
  assert.equal(load, null);
});

test('the real browser recovery actor reaches held Save admission, reload and exact retained-id retry', async () => {
  const {ctx} = recoveryPage(), storage = H.makeStorage(), a = await ctx.noteActorForTest(storage, false);
  let enter;
  const admitted = new Promise(resolve => { enter = resolve; }), key = 'session:composer-reload';
  a.open(key, 'original base', (text, capture) => { enter(capture); return new Promise(() => {}); });
  a.type('Uncertain note words.');
  const id = a.pill(key).id;
  a.tap('.opc-note-save');
  const first = await admitted;
  assert.equal(a.E.isOpen(), false);
  assert.equal(a.saved(id).sendId, first.operationId);
  a.remove();
  const b = await ctx.noteActorForTest(storage, false), received = [];
  b.open(key, 'newer fetched base', (text, capture) => { received.push(capture); return true; });
  assert.equal(b.box().value, 'Uncertain note words.');
  assert.equal(received.length, 0);
  b.tap('.opc-note-save'); await b.c.settled();
  assert.equal(received[0].operationId, first.operationId);
  assert.equal(received[0].base, 'original base');
  assert.equal(received[0].retry, true);
  assert.equal(b.c.state().pills[id], undefined);
  b.remove();
});
