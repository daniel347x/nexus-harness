'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
require('../static/refine-core.js');
require('../static/structure-pass.js');
require('../static/dictation.js');
const core = require('../static/composer-core.js');
const { create } = require('../static/composer.js');
const { mount } = require('../static/composer-view.js');
class Node {
  constructor(doc, tag = 'BUTTON') {
    this.ownerDocument = doc; this.tagName = tag; this.children = []; this.listeners = new Map();
    this.dataset = {}; this.attributes = {}; this.style = { setProperty() {} }; this.value = '';
    this.selectionStart = this.selectionEnd = this.scrollTop = 0; this.scrollHeight = 100;
    this.clientWidth = this.scrollWidth = 400; this.scrollLeft = 0; this.hidden = false;
  }
  addEventListener(type, fn) { if (!this.listeners.has(type)) this.listeners.set(type, new Set()); this.listeners.get(type).add(fn); }
  removeEventListener(type, fn) { this.listeners.get(type)?.delete(fn); }
  setAttribute(key, value) { this.attributes[key] = value; }
  setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; }
  append(...nodes) { for (const n of nodes) this.insertBefore(n, null); }
  insertBefore(n, next) {
    n.remove(); const at = next ? this.children.indexOf(next) : this.children.length;
    this.children.splice(at, 0, n); n.parentNode = this;
  }
  remove() { if (this.parentNode) this.parentNode.children.splice(this.parentNode.children.indexOf(this), 1); this.parentNode = null; }
  get nextSibling() { if (!this.parentNode) return null; return this.parentNode.children[this.parentNode.children.indexOf(this) + 1] || null; }
  fire(type, extra = {}) {
    const e = { pointerId: 1, pointerType: 'touch', clientX: 0, clientY: 0, detail: 0,
      preventDefault() {}, stopImmediatePropagation() {}, ...extra };
    for (const fn of this.listeners.get(type) || []) fn(e);
  }
}
function rig() {
  const doc = new Node(null, 'DOCUMENT'); doc.createElement = tag => new Node(doc, tag.toUpperCase());
  let serial = 0, questions = 0;
  const storage = new Map();
  const c = create({ core, window: {}, uuid: () => 'view-' + ++serial, selected: 'Manager A',
    storage: { getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v) },
    recorder: { start() {}, stop() {}, pause() {}, resume() {}, hasAudio: () => false },
    confirm: () => { questions++; return true; } });
  const options = { composer: c, box: 'main', textarea: new Node(doc, 'TEXTAREA'), strip: new Node(doc, 'DIV'),
    status: new Node(doc, 'DIV'), microphone: new Node(doc), chunkButton: new Node(doc),
    keyboardButton: new Node(doc), cancelSend: new Node(doc), restoreButton: new Node(doc),
    deleteButton: new Node(doc), undoButton: new Node(doc), sendButton: new Node(doc),
    ownerStatus: new Node(doc, 'DIV'), takeBack: new Node(doc) };
  const view = mount(options);
  const parts = id => {
    const pill = options.strip.children.find(n => n.children[0]?.dataset.id === id);
    return { pill, pick: pill.children[0], remove: pill.children[1] };
  };
  return { c, view, doc, o: options, parts, questions: () => questions };
}

test('typing reads and writes the core; pills retain their DOM identity on background paints', () => {
  const r = rig(); r.o.textarea.value = 'my words'; r.o.textarea.fire('input');
  assert.equal(r.c.state().pills.p1.text, 'my words');
  const first = r.parts('p1').pill;
  r.o.textarea.setSelectionRange(2, 2); r.o.textarea.scrollTop = 20;
  r.c.select('Manager B');
  assert.equal(r.parts('p1').pill, first);
  assert.equal(r.o.textarea.selectionStart, 2); assert.equal(r.o.textarea.scrollTop, 20);
  assert.equal(r.o.status.textContent, r.c.status('p1')); r.view.destroy();
});

test('a pill click switches the one textarea, and Delete asks once with Restore inline', () => {
  const r = rig(); r.c.type('p1', 'first'); r.c.plus('main'); r.c.type('p2', 'second');
  r.parts('p1').pick.fire('click');
  assert.equal(r.o.textarea.value, 'first'); assert.equal(r.o.textarea.selectionStart, 5);
  r.parts('p1').remove.fire('click'); assert.equal(r.questions(), 1);
  assert.equal(r.c.state().bin, 'p1'); assert.equal(r.o.restoreButton.hidden, false);
  r.o.restoreButton.fire('click'); assert.equal(r.c.state().shown.main, 'p1'); assert.equal(r.questions(), 1);
  r.view.destroy();
});

test('waiting is read-only with Cancel send, while status and pill nodes follow only core state', async () => {
  const r = rig(); let finish;
  r.c.register('main', { refine: () => new Promise(resolve => { finish = resolve; }), send: async () => ({ acknowledged: true }) });
  r.c.type('p1', 'words'); r.c.send('p1', { refineFirst: true }); r.c.tapPill('p1');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(r.o.textarea.readOnly, true); assert.equal(r.o.cancelSend.hidden, false);
  assert.match(r.o.status.textContent, /Waiting/); assert.equal(r.parts('p1').remove.disabled, true);
  r.o.cancelSend.fire('click'); assert.equal(r.o.textarea.readOnly, false);
  finish('Words.'); await r.c.settled();
  assert.equal(r.o.textarea.value, 'Words.'); assert.equal(r.o.cancelSend.hidden, true);
  r.view.destroy();
});

test('every recorder control presents the same Off, Recording and Paused core', () => {
  const r = rig();
  assert.equal(r.o.microphone.textContent, '🎙'); assert.equal(r.o.chunkButton.hidden, true);
  r.o.microphone.fire('click'); assert.equal(r.c.state().recorder.mode, 'recording');
  assert.equal(r.o.microphone.textContent, '⏸'); assert.equal(r.o.chunkButton.textContent, '⏎');
  assert.equal(r.o.keyboardButton.hidden, true);
  r.o.microphone.fire('click'); assert.equal(r.c.state().recorder.mode, 'paused');
  assert.equal(r.o.microphone.textContent, '▶'); assert.equal(r.o.chunkButton.textContent, '📤');
  assert.equal(r.o.microphone.dataset.state, 'paused');
  r.c.finish({ send: false }); r.view.destroy();
});

test('ownership is the only tab read-only state, with one take-back control', () => {
  const r = rig(); r.c.dispatch({ type: 'otherTab' });
  assert.equal(r.o.textarea.readOnly, true); assert.equal(r.o.ownerStatus.hidden, false);
  assert.equal(r.o.takeBack.hidden, false); assert.equal(r.o.microphone.disabled, true);
  r.o.takeBack.fire('click'); assert.equal(r.c.state().owner, true);
  assert.equal(r.o.textarea.readOnly, false); assert.equal(r.o.ownerStatus.hidden, true);
  r.view.destroy();
});

test('a closed single-text view clears only after its own adapter acknowledgement',async()=>{
  const r=rig();let acknowledge;
  r.c.register('sub',{send:()=>new Promise(resolve=>{acknowledge=resolve;})});
  r.c.openBox('sub','sub');const id=r.c.state().shown.sub;
  const textarea=new Node(r.doc,'TEXTAREA');
  const view=mount({composer:r.c,box:'sub',textarea,document:r.doc});
  r.c.type(id,'Reason held by the launch.');r.c.send(id);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(r.c.state().stack.includes('sub'),false);
  assert.equal(textarea.value,'Reason held by the launch.');
  assert.equal(r.c.state().pills[id].text,textarea.value);
  acknowledge({acknowledged:true});await r.c.settled();
  assert.equal(r.c.state().pills[id],undefined);
  assert.equal(r.c.state().shown.sub,null);
  assert.equal(textarea.value,'');
  view.destroy();r.view.destroy();
});

test('an earlier single-text acknowledgement cannot clear a reopened box with later words',async()=>{
  const r=rig();let acknowledge;
  r.c.register('new',{send:()=>new Promise(resolve=>{acknowledge=resolve;})});
  r.c.openBox('new','new');const first=r.c.state().shown.new;
  const textarea=new Node(r.doc,'TEXTAREA');
  const view=mount({composer:r.c,box:'new',textarea,document:r.doc});
  r.c.type(first,'Earlier paragraphs.');r.c.send(first);
  await new Promise(resolve=>setImmediate(resolve));
  r.c.openBox('new','new');const later=r.c.state().shown.new;
  assert.notEqual(later,first);r.c.type(later,'Later paragraphs.');
  acknowledge({acknowledged:true});await r.c.settled();
  assert.equal(r.c.state().pills[first],undefined);
  assert.equal(r.c.state().pills[later].text,'Later paragraphs.');
  assert.equal(textarea.value,'Later paragraphs.');
  view.destroy();r.view.destroy();
});

test('refused cleanup keeps the pill error cue without blocking a later explicit Send', async () => {
  const r = rig(); r.c.register('main', {
    refine: async () => { throw Error('cleanup refused'); },
    send: async () => ({acknowledged:true}),
  });
  r.c.type('p1', 'raw words'); r.c.refine('p1'); await r.c.settled();
  assert.equal(r.c.state().pills.p1.phase, 'writing');
  assert.equal(r.parts('p1').pick.dataset.mark, 'failed');
  assert.equal(r.parts('p1').pick.children[1].textContent, '!');
  assert.equal(r.o.textarea.value, 'raw words');
  assert.equal(r.o.textarea.readOnly, false);
  assert.equal(r.o.sendButton.disabled, false);
  r.o.sendButton.fire('click'); await r.c.settled();
  assert.equal(r.c.state().pills.p1, undefined);
  r.view.destroy();
});

test('destroy removes every view listener, chip and subscription without deleting core words', () => {
  const r = rig(); r.c.type('p1', 'kept'); const pick = r.parts('p1').pick;
  r.view.destroy(); assert.equal(r.o.strip.children.length, 0);
  assert.ok([...r.doc.listeners.values()].every(set => set.size === 0));
  assert.ok([...pick.listeners.values()].every(set => set.size === 0));
  assert.equal(r.c.state().pills.p1.text, 'kept');
  r.o.textarea.value = 'detached edit'; r.o.textarea.fire('input'); assert.equal(r.c.state().pills.p1.text, 'kept');
});
