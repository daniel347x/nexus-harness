const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {AsyncLocalStorage} = require('node:async_hooks');
const {page, element} = require('./dictation-scopes-fixture.cjs');

// Exercise the real originActor and child controller. Only DOM navigation and
// browser message tasks are inert: the sender is the realm running each task.
function originRig() {
  const origin = 'http://127.0.0.1:18001', top = {}, neutral = {}, listeners = new Map();
  const realm = new AsyncLocalStorage();
  let child, childOrigin;
  const turns = [];
  const listen = (window, fn) => {
    if (!listeners.has(window)) listeners.set(window, new Set());
    listeners.get(window).add(fn);
  };
  const messageTo = window => (data, targetOrigin) => {
    const source = realm.getStore() || top, sourceOrigin = source === child?.ctx ? childOrigin : origin;
    const destination = window === child?.ctx ? childOrigin : origin;
    assert.equal(targetOrigin === '*' || targetOrigin === destination, true);
    turns.push({source, window, data, targetOrigin});
    queueMicrotask(() => realm.run(window, () => {
        for (const fn of listeners.get(window) || []) fn({source, origin: sourceOrigin, data});
    }));
  };
  neutral.parent = top;
  neutral.addEventListener = (name, fn) => { assert.equal(name, 'message'); listen(neutral, fn); };
  neutral.removeEventListener = (name, fn) => listeners.get(neutral)?.delete(fn);
  neutral.postMessage = messageTo(neutral);
  const d = {defaultView: neutral};
  const body = element('body', d);
  d.body = body;
  let childFrame;
  d.querySelector = selector => { assert.equal(selector, 'iframe'); return childFrame; };
  d.createElement = tag => {
    const node = element(tag, d);
    if (tag === 'iframe') {
      childFrame = node; child = page();
      child.ctx.parent = neutral;
      child.ctx.Event = class { constructor(type) { this.type = type; } };
      child.ctx.addEventListener = (name, fn) => { if (name === 'message') listen(child.ctx, fn); };
      child.ctx.postMessage = messageTo(child.ctx);
      const create = child.document.createElement;
      child.document.createElement = name => {
        const n = create(name); n.dispatchEvent = event => n.fire(event.type); return n;
      };
      node.contentWindow = child.ctx;
    }
    return node;
  };
  const append = body.append.bind(body);
  body.append = (...nodes) => {
    append(...nodes);
    for (const node of nodes) {
      if (node.tagName === 'SCRIPT') {
        vm.runInContext(node.textContent, neutral);
        node.onload?.();
      } else if (node.tagName === 'IFRAME') {
        childOrigin = new URL(node.src).origin;
        child.ctx.location = {origin: childOrigin};
        realm.run(child.ctx, () => {
          vm.runInContext(fs.readFileSync(path.join(__dirname, 'composer-note-origin.js'), 'utf8'), child.ctx);
        });
      }
    }
  };
  neutral.document = d; vm.createContext(neutral);
  const topDoc = {
    createElement() {
      const frame = element('iframe', topDoc);
      frame.contentDocument = d; frame.contentWindow = neutral;
      return frame;
    }
  };
  topDoc.body = element('body', topDoc);
  const topAppend = topDoc.body.append.bind(topDoc.body);
  topDoc.body.append = frame => {
    topAppend(frame);
    queueMicrotask(() => { body.dataset.composerNoteFrame = 'ready'; frame.fire('load'); });
  };
  Object.assign(top, {document: topDoc, URL, location: {href: origin + '/transcription-pane/tests/note-editor.html', origin}});
  vm.createContext(top);
  const source = fs.readFileSync(process.env.COMPOSER_NOTE_BROWSER_SOURCE ||
    path.join(__dirname, 'composer-note-browser.js'), 'utf8');
  vm.runInContext(source.replace('globalThis.runComposerNoteRecovery = runComposerNoteRecovery;',
    'globalThis.originActorForTest = originActor; globalThis.runComposerNoteRecovery = runComposerNoteRecovery;'), top);
  return {top, neutral, turns, get child() { return child; }};
}

test('the real origin actor sends requests from its neutral parent and receives actual note observations', async () => {
  const rig = originRig(), actor = await rig.top.originActorForTest('localhost');
  let answer;
  actor.request('open', {key: 'session:relay', sheet: true}).then(value => { answer = value; });
  // Drain message and note microtasks, not an elapsed-time wait or a browser retry.
  for (let i = 0; i < 30; i++) await Promise.resolve();
  assert.ok(answer, 'The real child accepted the request from its own parent: ' +
    JSON.stringify(rig.turns.map(t => ({type: t.data.type, toChild: t.window === rig.child.ctx,
      fromNeutral: t.source === rig.neutral, targetOrigin: t.targetOrigin}))));
  assert.equal(answer.base, 'original base');
  assert.equal(answer.owner, true);
  const request = rig.turns.find(t => t.window === rig.child.ctx && t.data.type === 'composer note origin request');
  assert.equal(request.source, rig.neutral);
  assert.equal(request.targetOrigin, 'http://localhost:18001');
  const typed = await actor.request('type', {text: 'Exact relayed words.\n '});
  assert.equal(typed.text, 'Exact relayed words.\n ');
  assert.equal(typed.stored.text, typed.text);
  const saved = await actor.request('save');
  assert.equal(saved.open, false);
  assert.equal(saved.saves[0].text, typed.text);
  assert.equal(saved.saves[0].capture.base, 'original base');
  await actor.request('destroy'); actor.remove();
});
