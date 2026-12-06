'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
require('../static/refine-core.js'); require('../static/structure-pass.js'); require('../static/dictation.js');
const core = require('../static/composer-core.js'), {create} = require('../static/composer.js');
const view = require('../static/composer-view.js');
const source = fs.readFileSync(path.join(__dirname, '../static/m.js'), 'utf8');
const mount = source.match(/^  function mountLaunchComposers\(\) \{[\s\S]*?^  \}/m)?.[0];
assert.ok(mount, 'the exact current launch mount is present');
class Node {
  constructor(doc, tag = 'BUTTON') {
    this.ownerDocument = doc; this.tagName = tag; this.children = []; this.dataset = {}; this.style = {setProperty() {}};
    this.value = ''; this.selectionStart = this.selectionEnd = this.scrollTop = 0; this.scrollHeight = 100;
    this.hidden = false;
  }
  addEventListener() {} removeEventListener() {} setAttribute() {}
  append(...items) {for (const item of items) {item.parentNode = this; this.children.push(item);}}
  after(...items) {this.parentNode.append(...items);}
  setSelectionRange(a, b) {this.selectionStart = a; this.selectionEnd = b;}
}
test('both launch forms show the real nonblocking snapshot error in their own existing inline work line', async () => {
  let failed = false, serial = 0;
  const saved = new Map(), doc = {activeElement: null, addEventListener() {}, createElement: tag => new Node(doc, tag)};
  const nodes = new Map(), el = id => {
    if (!nodes.has(id)) nodes.set(id, new Node(doc, id.endsWith('-added') ? 'TEXTAREA' : 'BUTTON'));
    return nodes.get(id);
  };
  for (const which of ['sub', 'new']) el(which + '-form').append(el(which + '-added'));
  const c = create({core, window: {}, uuid: () => 'launch-cue-' + ++serial,
    storage: {getItem: key => saved.get(key), setItem: (key, value) => {if (failed) throw Error('Inert full store.'); saved.set(key, value);}}});
  for (const which of ['sub', 'new']) c.openBox(which, which);
  vm.runInNewContext('(' + mount + ')()', {composer: c, document: doc, opcComposerView: view,
    ADDED: {sub: {}, new: {}}, $: el, element: (tag, text, cls) => {const node = new Node(doc, tag); node.className = cls; return node;},
    paintAdded() {}});
  failed = true;
  for (const which of ['sub', 'new']) {
    const id = c.state().shown[which];
    c.type(id, 'Kept ' + which + ' words.');
    const line = el(which + '-form').children.find(node => node.className === 'opc-structure-text');
    assert.equal(line.parentNode, el(which + '-form'));
    assert.equal(line.dataset.error, 'true');
    assert.equal(line.textContent, 'Composer words remain on this page, but could not be saved for reload: Inert full store.');
    assert.equal(c.state().pills[id].text, 'Kept ' + which + ' words.');
    assert.equal(el(which + '-added').readOnly, false);
  }
  failed = false;
  c.type(c.state().shown.sub, 'Kept sub words.');
  for (const which of ['sub', 'new']) {
    const line = el(which + '-form').children.find(node => node.className === 'opc-structure-text');
    assert.equal(line.dataset.error, 'false');
    assert.doesNotMatch(line.textContent, /could not be saved/);
  }
  await c.destroy();
});

test('launch form microphone tooltip suffixes ElevenLabs Scribe once from remembered base title, never by word matching', async () => {
  let serial = 0;
  const saved = new Map(), doc = {activeElement: null, addEventListener() {}, createElement: tag => new Node(doc, tag)};
  const nodes = new Map(), el = id => {
    if (!nodes.has(id)) nodes.set(id, new Node(doc, id.endsWith('-added') ? 'TEXTAREA' : 'BUTTON'));
    return nodes.get(id);
  };
  for (const which of ['sub', 'new']) el(which + '-form').append(el(which + '-added'));
  const c = create({core, window: {}, uuid: () => 'launch-tip-' + ++serial,
    storage: {getItem: key => saved.get(key), setItem: (key, value) => saved.set(key, value)}});
  for (const which of ['sub', 'new']) c.openBox(which, which);
  const subs = [];
  const wrappedComposer = {...c, subscribe: fn => { subs.push(fn); return c.subscribe(fn); }};
  vm.runInNewContext('(' + mount + ')()', {composer: wrappedComposer, document: doc, opcComposerView: view,
    ADDED: {sub: {}, new: {}}, $: el, element: (tag, text, cls) => {const node = new Node(doc, tag); node.className = cls; return node;},
    paintAdded() {}});
  const mic = which => el(which + '-form').children.find(n => n.className === 'opc-dictation-controls').children[0];
  const expectedBase = c.recorderLine();
  for (const which of ['sub', 'new']) {
    assert.equal(mic(which).title, expectedBase + ' · ElevenLabs Scribe');
  }
  // Subsequent composer updates repaint the base title and re-append the suffix once.
  c.type(c.state().shown.sub, 'hello');
  assert.equal(mic('sub').title, expectedBase + ' · ElevenLabs Scribe');
  // Re-invoking the suffix subscriber directly without opcComposerView overwriting title never doubles the suffix.
  const subTitleListener = subs[1];
  subTitleListener(c.state());
  subTitleListener(c.state());
  assert.equal(mic('sub').title, expectedBase + ' · ElevenLabs Scribe');
  // A reworded base title (even mentioning ElevenLabs) gets the suffix once, never skipped or doubled by prose checks.
  mic('sub').title = 'Voice via ElevenLabs mic';
  subTitleListener(c.state());
  assert.equal(mic('sub').title, 'Voice via ElevenLabs mic · ElevenLabs Scribe');
  subTitleListener(c.state());
  assert.equal(mic('sub').title, 'Voice via ElevenLabs mic · ElevenLabs Scribe');
  await c.destroy();
});
