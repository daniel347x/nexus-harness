'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const STATIC = path.join(__dirname, '..', 'static');
const plain = v => JSON.parse(JSON.stringify(v));

class FakeClassList {
  constructor(node) { this.node = node; this.set = new Set(); }
  add(...names) { for (const n of names) if (n) this.set.add(n); this._sync(); }
  remove(...names) { for (const n of names) this.set.delete(n); this._sync(); }
  toggle(n, force) { const on = force === undefined ? !this.set.has(n) : !!force; if (on) this.set.add(n); else this.set.delete(n); this._sync(); return on; }
  contains(n) { return this.set.has(n); }
  _sync() { this.node._className = [...this.set].join(' '); }
}

class FakeNode {
  constructor(doc, tag = 'DIV') {
    this.ownerDocument = doc;
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.listeners = new Map();
    this.dataset = {};
    this.attributes = {};
    this.style = { setProperty() {}, transform: '', maxHeight: '' };
    this.classList = new FakeClassList(this);
    this._className = '';
    this._text = '';
    this.value = '';
    this.hidden = false;
    this.disabled = false;
    this.readOnly = false;
    this.selectionStart = 0;
    this.selectionEnd = 0;
    this.scrollTop = 0;
    this.scrollHeight = 100;
    this.clientWidth = 400;
    this.scrollWidth = 400;
    this.scrollLeft = 0;
    this.offsetWidth = 100;
    this.offsetLeft = 0;
    this.parentNode = null;
  }
  get className() { return this._className; }
  set className(v) {
    this.classList.set = new Set(String(v || '').split(/\s+/).filter(Boolean));
    this._className = [...this.classList.set].join(' ');
  }
  get textContent() {
    if (!this.children.length) return this._text;
    return this.children.map(c => c.textContent).join('');
  }
  set textContent(v) { this.children = []; this._text = String(v ?? ''); }
  get isConnected() { let cur = this; while (cur) { if (cur.tagName === 'DOCUMENT' || cur.tagName === 'BODY') return true; cur = cur.parentNode; } return false; }
  addEventListener(type, fn) { if (!this.listeners.has(type)) this.listeners.set(type, new Set()); this.listeners.get(type).add(fn); }
  removeEventListener(type, fn) { this.listeners.get(type)?.delete(fn); }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  getAttribute(k) { return this.attributes[k] ?? null; }
  setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; }
  focus() { if (this.ownerDocument) this.ownerDocument.activeElement = this; }
  append(...nodes) { for (const n of nodes) if (n) this.insertBefore(n, null); }
  insertBefore(n, next) {
    n.remove();
    const at = next ? this.children.indexOf(next) : this.children.length;
    this.children.splice(at < 0 ? this.children.length : at, 0, n);
    n.parentNode = this;
  }
  remove() {
    if (this.parentNode) {
      const idx = this.parentNode.children.indexOf(this);
      if (idx >= 0) this.parentNode.children.splice(idx, 1);
      this.parentNode = null;
    }
  }
  get nextSibling() {
    if (!this.parentNode) return null;
    const idx = this.parentNode.children.indexOf(this);
    return idx >= 0 ? (this.parentNode.children[idx + 1] || null) : null;
  }
  contains(target) {
    if (target === this) return true;
    return this.children.some(c => c.contains(target));
  }
  matches(sel) {
    for (const part of sel.split(',').map(s => s.trim())) {
      if (part.startsWith('.')) {
        const classes = part.slice(1).split('.');
        if (classes.every(c => this.classList.contains(c))) return true;
      } else if (part.toUpperCase() === this.tagName) {
        return true;
      }
    }
    return false;
  }
  closest(sel) {
    let cur = this;
    while (cur) { if (cur.matches(sel)) return cur; cur = cur.parentNode; }
    return null;
  }
  querySelectorAll(sel) {
    const out = [];
    const walk = n => {
      for (const c of n.children) {
        if (c.matches(sel)) out.push(c);
        walk(c);
      }
    };
    walk(this);
    return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  click() { if (!this.disabled) this.fire('click', { detail: 1 }); }
  fire(type, extra = {}) {
    const e = {
      type,
      target: this,
      isPrimary: true,
      button: 0,
      pointerId: 1,
      pointerType: 'touch',
      clientX: 0,
      clientY: 0,
      detail: 0,
      preventDefault() { this.defaultPrevented = true; },
      stopPropagation() {},
      stopImmediatePropagation() {},
      ...extra,
    };
    for (const fn of [...(this.listeners.get(type) || [])]) fn(e);
    return e;
  }
}

function createFakeTimers() {
  let now = 1000, nextId = 1;
  const tasks = new Map();
  return {
    now: () => now,
    setTimeout(fn, ms = 0) { const id = nextId++; tasks.set(id, { fn, at: now + ms }); return id; },
    clearTimeout(id) { tasks.delete(id); },
    advance(ms) {
      const target = now + ms;
      for (;;) {
        let best = null;
        for (const [id, t] of tasks) if (t.at <= target && (!best || t.at < best.at)) best = { id, ...t };
        if (!best) break;
        now = best.at;
        tasks.delete(best.id);
        best.fn();
      }
      now = target;
    },
  };
}

function createEnv({ sheet = false, callHandler, deliverHandler, noteSaveHandler, storageMap = new Map(), timers = null } = {}) {
  const doc = new FakeNode(null, 'DOCUMENT');
  doc.body = new FakeNode(doc, 'BODY');
  doc.children.push(doc.body);
  doc.activeElement = null;
  doc.createElement = tag => new FakeNode(doc, tag);
  const winListeners = new Map();
  const fakeTimers = timers || createFakeTimers();

  const localStorage = {
    getItem: k => storageMap.has(k) ? storageMap.get(k) : null,
    setItem: (k, v) => storageMap.set(k, String(v)),
    removeItem: k => storageMap.delete(k),
  };

  let uuidSeq = 0;
  const delivered = [], savedNotes = [], llmCalls = [], notices = [];

  const ctx = {
    console,
    Date,
    Math,
    JSON,
    RegExp,
    Array,
    Object,
    String,
    Number,
    Boolean,
    Set,
    Map,
    Uint8Array,
    Error,
    TypeError,
    SyntaxError,
    Promise,
    AbortController,
    DOMException,
    URLSearchParams,
    TextEncoder,
    Event: class Event { constructor(t) { this.type = t; } },
    performance: { now: () => fakeTimers.now() },
    setTimeout: (fn, ms) => fakeTimers.setTimeout(fn, ms),
    clearTimeout: id => fakeTimers.clearTimeout(id),
    document: doc,
    localStorage,
    innerWidth: 1024,
    innerHeight: 800,
    confirm: () => true,
    crypto: { randomUUID: () => 'uuid-' + ++uuidSeq },
    addEventListener(type, fn) { if (!winListeners.has(type)) winListeners.set(type, new Set()); winListeners.get(type).add(fn); },
    removeEventListener(type, fn) { winListeners.get(type)?.delete(fn); },
    dispatchEvent(ev) { for (const fn of winListeners.get(ev.type) || []) fn(ev); },
    opcAppMetadata: {
      get: () => ({
        note_parts: {
          kinds: ['dan', 'summary', 'overview'],
          sources: ['human_typed', 'writer_structured', 'model_verified'],
          labels: { dan: "**Dan's words:**", topic: '**Topic summary:**', overview: '**Opening overview:**' },
          note_limit: 16000,
        },
      }),
    },
    opcModelDescriptors: {
      ready: async () => {},
      subscribe: () => () => {},
      models: {
        claude_max: { note_writer: { default: { effort: 'medium' } } },
        efforts: { canonical: ['low', 'medium', 'high', 'xhigh', 'max'], costly_reminder: { xhigh: 'xhigh', max: 'max' } },
        refine: { output_policies: { default: { default_tokens: 4096, max_tokens: 16000 }, overrides: [] }, think_clamps: [] },
      },
    },
    opcRefineSettings: () => ({
      provider: 'anthropic',
      model: 'claude-opus-5-5',
      apiKey: '',
      thinking: 'medium',
      outputTokens: 4096,
      historyMode: 'budgeted',
      budgetKb: 100,
    }),
    opcRefineResolver: {
      KEYS: { think: 'refine_think' },
      resolveRefineSettings: () => ({
        provider: 'anthropic',
        model: 'claude-opus-5-5',
        thinking: 'medium',
        outputTokens: 4096,
        historyMode: 'budgeted',
        budget: 100,
        parts: vm.runInContext('({ system: REFINE_DEFAULT_SYSTEM_PROMPT, context: REFINE_DEFAULT_CONTEXT_PREAMBLE, transcription: REFINE_DEFAULT_TRANSCRIPTION_PREAMBLE, finalfence: REFINE_DEFAULT_FINAL_FENCE })', ctx),
      }),
    },
    opcContextService: {
      create: () => ({
        readAroundTurn: async (itemKey, choice, opts) => ({
          schemaVersion: 1,
          kind: itemKey.includes('call') ? 'call' : 'message',
          item: itemKey.includes('call')
            ? 'Bash (error)\n\nInput:\n{"cmd":"pytest"}\n\nOutput:\nAssertionError'
            : 'Assistant: We proposed keeping the structure agent and adding a block planner.',
          history: '[USER]\nEarlier turn\n\n---\n\n[ASSISTANT]\nEarlier reply',
          historyBoundaries: [{ end: 19 }, { end: 57 }],
          after: opts?.surroundings ? 'Later turn in finished older Manager session.' : 'Immediate next turn.',
          historyBytes: 57,
          afterBytes: 20,
        }),
        readSessionNoteHistory: async () => ({
          schemaVersion: 1,
          kind: 'session',
          history: '[USER]\nSession start\n\n---\n\n[ASSISTANT]\nSession reply',
          historyBytes: 52,
          after: '',
          afterBytes: 0,
        }),
      }),
    },
    opcManagerOrder: {
      extract: names => {
        for (const n of names || []) {
          const m = /Manager-Session-(\d+)/.exec(String(n || ''));
          if (m) return Number(m[1]);
        }
        return null;
      },
    },
    opcOlderManager: {
      judge: (order, hereNames, curNames) => {
        const h = order.extract(hereNames), c = order.extract(curNames);
        return h && c && h < c ? { here: h, current: c } : null;
      },
    },
    fetch: async () => ({ ok: true, json: async () => ({ schemaVersion: 1, item: 'Assistant\nFull message body.' }) }),
  };
  ctx.globalThis = ctx;
  ctx.window = ctx;
  doc.defaultView = ctx;
  vm.createContext(ctx);

  for (const file of [
    'refine-defaults.js', 'refine-core.js', 'structure-pass.js', 'dictation.js',
    'composer-core.js', 'composer.js', 'composer-view.js', 'block-planner.js',
    'note-editor.js', 'reply.js',
  ]) {
    vm.runInContext(fs.readFileSync(path.join(STATIC, file), 'utf8'), ctx, { filename: file });
  }

  // Intercept opcRefineCore.callWithRetry deterministically in-process
  const origCore = ctx.opcRefineCore;
  ctx.opcRefineCore = Object.freeze({
    ...origCore,
    callWithRetry: async req => {
      llmCalls.push(req);
      if (callHandler) return callHandler(req, llmCalls.length);
      return { text: '[]', cost: null, cache: { read: 1000, write: 50 } };
    },
  });

  // Wire fake recorder on page composer
  let recAudio = false;
  const chunksOut = [];
  const recorder = {
    start: () => {},
    stop: () => {},
    pause: () => {},
    resume: () => {},
    hasAudio: () => recAudio,
    cut: () => { recAudio = false; return 'pcm-' + (chunksOut.length + 1); },
    transcribe: async () => chunksOut.shift() || { text: '' },
    destroy: () => {},
  };
  const comp = ctx.opcComposer.get({
    window: ctx,
    storage: localStorage,
    uuid: () => 'id-' + ++uuidSeq,
    recorder,
    notice: (t, err) => notices.push({ text: t, error: !!err }),
  });

  ctx.opcNoteEditor.configure({ sheet, notify: (t, err) => notices.push({ text: t, error: !!err }) });
  ctx.opcReply.configure({
    sheet,
    host: {
      target: () => ({ session: 'claude:mgr-100', name: 'Manager-Session-100' }),
      origin: () => ({ session: 'claude:mgr-100', executionId: 'mgr-100' }),
      managerPair: session => session === 'claude:mgr-90' ? {
        here: { session: 'claude:mgr-90', names: ['Manager-Session-90'], row: { session: 'claude:mgr-90', executionId: 'mgr-90' } },
        current: { session: 'claude:mgr-100', names: ['Manager-Session-100'], row: { session: 'claude:mgr-100', executionId: 'mgr-100' } },
      } : null,
      managerOrigin: async row => row,
      deliver: async context => {
        if (deliverHandler) return deliverHandler(context);
        delivered.push(context);
        return { acknowledged: true, sendId: context.sendId };
      },
      focus() {},
    },
  });

  return {
    ctx,
    doc,
    comp,
    timers: fakeTimers,
    storageMap,
    llmCalls,
    delivered,
    savedNotes,
    notices,
    pushChunk(text) { recAudio = true; chunksOut.push({ text }); },
    noteSave: async (text, capture) => {
      if (noteSaveHandler) return noteSaveHandler(text, capture);
      savedNotes.push({ text, capture });
      return { ok: true };
    },
  };
}

for (const sheet of [false, true]) {
  test(`Reply (${sheet ? 'phone /m' : 'desktop'}): chunks -> idle structure -> plan -> Two-Box pills -> clean Send (0 extra LLM calls)`, async () => {
    const stages = [];
    const env = createEnv({
      sheet,
      callHandler: async req => {
        if (req.user.includes('STRUCTURE MODE')) {
          stages.push('structure');
          // Verify Spec §1.1 cache fix: Reply structure carries REPLY_EMOJI_GRANT just like refine!
          assert.ok(req.system.includes('EXPLICIT EMOJI FEEDBACK IN REPLY'));
          return {
            text: JSON.stringify([{
              op: 'heading',
              find: 'Keep the structure agent as is for headings.',
              replace: '## Structure agent\nKeep the structure agent as is for headings.',
            }]),
            cache: { read: 2000, write: 100 },
          };
        }
        if (req.user.includes('<numbered-draft>')) {
          stages.push('plan');
          return {
            text: JSON.stringify({
              blocks: [
                { id: 'b1', kind: 'related', heading: 'Structure agent', summary: 'You proposed keeping the structure agent.', ranges: [[1, 2]], glue: [] },
                { id: 'b2', kind: 'words', heading: 'Side idea', ranges: [[4, 4]], glue: [] },
              ],
              omit: [],
              feedback: null,
            }),
            cache: { read: 0, write: 2100 },
          };
        }
        stages.push('chunk');
        return { text: req.user.includes('second chunk') ? 'Also check mobile scroll.' : 'Keep the structure agent as is for headings.', cache: { read: 2000, write: 50 } };
      },
    });

    const opened = env.ctx.opcReply.open({
      star: { key: 'item:claude:mgr-100@m1' },
      archived: false,
      who: 'assistant',
      speaker: 'Manager',
      text: 'We proposed keeping the structure agent.',
    });
    assert.equal(opened, true);

    // Only TWO controls exist in .opc-note-actions: Record and refine + Send; zero deleted controls
    const layer = env.doc.body.querySelector('.opc-note-editor');
    assert.equal(layer.dataset.layout, sheet ? 'sheet' : 'panel');
    assert.equal(layer.querySelector('.opc-note-refine'), null);
    assert.equal(layer.querySelector('.opc-note-after'), null);
    assert.equal(layer.querySelector('.opc-note-ras'), null);
    assert.equal(layer.querySelector('.opc-reply-full'), null);
    assert.equal(layer.querySelector('.opc-reply-tick'), null);
    assert.equal(layer.querySelector('.opc-note-picker'), null);
    assert.ok(layer.querySelector('.opc-dictation-mic').textContent.includes('Record and refine'));

    // Dictate 2 chunks
    env.comp.record();
    env.pushChunk('first chunk');
    env.comp.chunk();
    env.pushChunk('second chunk');
    env.comp.pause();
    await env.comp.settled();

    assert.deepEqual(stages, ['chunk', 'chunk', 'structure', 'plan']);

    // Pills rendered & selected by default, preview shows first pill
    const pills = layer.querySelectorAll('.opc-plan-pill');
    assert.equal(pills.length, 2);
    assert.equal(pills[0].dataset.selected, 'true');
    assert.equal(pills[1].dataset.selected, 'true');
    assert.equal(layer.querySelector('.opc-note-save').textContent, 'Send · 2');
    assert.ok(layer.querySelector('.opc-plan-dan-words').textContent.includes('## Structure agent'));

    // Tap pill 2 (<450ms, <=12px): previews pill 2 without deselecting
    pills[1].fire('pointerdown', { clientX: 10, clientY: 10 });
    env.timers.advance(80);
    pills[1].fire('pointerup', { clientX: 12, clientY: 10 });
    assert.equal(pills[1].dataset.active, 'true');
    assert.equal(pills[1].dataset.selected, 'true');
    assert.equal(layer.querySelector('.opc-plan-dan-words').textContent, 'Also check mobile scroll.');

    // Swipe >12px cancels BOTH tap and hold
    pills[0].fire('pointerdown', { clientX: 10, clientY: 10 });
    pills[0].fire('pointermove', { clientX: 30, clientY: 10 });
    env.timers.advance(500);
    pills[0].fire('pointerup', { clientX: 30, clientY: 10 });
    assert.equal(pills[0].dataset.selected, 'true');
    assert.equal(pills[1].dataset.active, 'true');

    // Press and hold 450ms on pill 2 toggles selection OFF -> Send · 1
    pills[1].fire('pointerdown', { clientX: 10, clientY: 10 });
    env.timers.advance(460);
    pills[1].fire('pointerup', { clientX: 10, clientY: 10 });
    assert.equal(pills[1].dataset.selected, 'false');
    assert.equal(layer.querySelector('.opc-note-save').textContent, 'Send · 1');

    // Right-click toggles selection back ON, then OFF again
    pills[1].fire('contextmenu');
    assert.equal(pills[1].dataset.selected, 'true');
    pills[1].fire('contextmenu');
    assert.equal(pills[1].dataset.selected, 'false');

    // Clean Send: ZERO extra LLM calls!
    const callsBeforeSend = env.llmCalls.length;
    layer.querySelector('.opc-note-save').click();
    await env.comp.settled();
    assert.equal(env.llmCalls.length, callsBeforeSend);
    assert.equal(env.delivered.length, 1);
    assert.ok(env.delivered[0].text.includes('## Structure agent\nKeep the structure agent as is for headings.'));
    assert.ok(!env.delivered[0].text.includes('Also check mobile scroll.'));
    assert.equal(env.delivered[0].replySegments.filter(s => s.kind === 'quote').length, 1);
    assert.equal(env.delivered[0].replySegments.filter(s => s.kind === 'dan').length, 1);
  });
}

test('Mid-text edit during in-flight plan uses snapshot rule (zero shifted ranges) and re-plans with <previous-plan>', async () => {
  let resolveFirstPlan;
  let planCount = 0;
  const seenPrevPlans = [];
  const env = createEnv({
    callHandler: async req => {
      if (req.user.includes('STRUCTURE MODE')) return { text: '[]', cache: { read: 0, write: 10 } };
      if (req.user.includes('<numbered-draft>')) {
        planCount++;
        seenPrevPlans.push(req.user.includes('<previous-plan>'));
        if (planCount === 1) {
          await new Promise(r => { resolveFirstPlan = r; });
          return {
            text: JSON.stringify({
              blocks: [{ id: 'b1', kind: 'related', heading: 'First', summary: 'Summary 1.', ranges: [[1, 2]], glue: [] }],
              omit: [],
              feedback: null,
            }),
          };
        }
        return {
          text: JSON.stringify({
            blocks: [{ id: 'b1', kind: 'related', heading: 'First', summary: 'keep', ranges: [[1, 3]], glue: [] }],
            omit: [],
            feedback: null,
          }),
        };
      }
      return { text: 'ok' };
    },
  });

  env.ctx.opcReply.open({ star: { key: 'item:claude:mgr-100@m2' }, archived: false, who: 'assistant', text: 'Turn' });
  const ta = env.doc.body.querySelector('.opc-note-text');
  ta.value = 'Line 1\nLine 2';
  ta.fire('input');
  env.timers.advance(1550); // debounce triggers structure -> plan #1

  // Wait until plan #1 is in flight
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  assert.equal(planCount, 1);

  // Mid-text edit WHILE plan #1 is still in flight!
  ta.value = 'Line 1\nInserted middle line\nLine 2';
  ta.fire('input');

  // Resolve plan #1 (computed on 2-line snapshot!)
  resolveFirstPlan();
  await env.comp.settled();

  // Plan #2 automatically ran on the 3-line text with <previous-plan>, reusing summary:"keep"
  assert.equal(planCount, 2);
  assert.deepEqual(seenPrevPlans, [false, true]);
  const r = env.ctx.opcReply.reply('item:claude:mgr-100@m2');
  assert.equal(r.plan.snapshotText, 'Line 1\nInserted middle line\nLine 2');
  assert.equal(r.plan.blocks[0].summary, 'Summary 1.');
  assert.equal(r.plan.blocks[0].keptSummary, true);
  assert.equal(r.plan.blocks[0].danText, 'Line 1\nInserted middle line\nLine 2');
});

test('Dirty Send runs one final pass; failed plan aborts Send cleanly; retained-id retry skips re-plan', async () => {
  let failPlan = true, failSend = true, planRuns = 0;
  const env = createEnv({
    callHandler: async req => {
      if (req.user.includes('STRUCTURE MODE')) return { text: '[]' };
      if (req.user.includes('<numbered-draft>')) {
        planRuns++;
        if (failPlan) throw new Error('planner 503');
        return {
          text: JSON.stringify({
            blocks: [{ id: 'b1', kind: 'words', heading: 'Direct', ranges: [[1, 1]], glue: [] }],
            omit: [],
            feedback: { request: 'rate with emoji', answer: '🚀' },
          }),
        };
      }
      return { text: 'ok' };
    },
    deliverHandler: async context => {
      if (failSend) throw new Error('network dropped');
      env.delivered.push(context);
      return { acknowledged: true, sendId: context.sendId };
    },
  });

  env.ctx.opcReply.open({ star: { key: 'item:claude:mgr-100@m3' }, archived: false, who: 'assistant', text: 'Turn' });
  const ta = env.doc.body.querySelector('.opc-note-text');
  ta.value = 'Quick reply, rate with emoji';
  ta.fire('input');

  // Dirty Send while planner fails -> nothing sent, words stay
  env.doc.body.querySelector('.opc-note-save').click();
  await env.comp.settled();
  assert.equal(planRuns, 1);
  assert.equal(env.delivered.length, 0);
  const pill = env.comp.state().pills[env.comp.state().order['reply:item:claude:mgr-100@m3'][0]];
  assert.equal(pill.phase, 'writing');
  assert.equal(pill.text, 'Quick reply, rate with emoji');

  // Reopen, planner succeeds, first Send fails (keeps sendId + submittedPayload!)
  failPlan = false;
  env.ctx.opcReply.open({ star: { key: 'item:claude:mgr-100@m3' }, archived: false, who: 'assistant', text: 'Turn' });
  env.doc.body.querySelector('.opc-note-save').click();
  await env.comp.settled();
  assert.equal(planRuns, 2);
  const failedPill = env.comp.state().pills[env.comp.state().order['reply:item:claude:mgr-100@m3'][0]];
  assert.equal(failedPill.phase, 'failed');
  assert.ok(failedPill.sendId);
  assert.ok(failedPill.meta.submittedPayload);
  const savedId = failedPill.sendId;

  // Retry Send succeeds with SAME sendId and ZERO extra planner calls, including emoji feedback pill!
  failSend = false;
  env.ctx.opcReply.open({ star: { key: 'item:claude:mgr-100@m3' }, archived: false, who: 'assistant', text: 'Turn' });
  env.doc.body.querySelector('.opc-note-save').click();
  await env.comp.settled();
  assert.equal(planRuns, 2);
  assert.equal(env.delivered.length, 1);
  assert.equal(env.delivered[0].sendId, savedId);
  assert.ok(env.delivered[0].text.includes('Quick reply, rate with emoji'));
  assert.ok(env.delivered[0].text.includes('🚀'));
});

test('Older-Manager switch invalidates plan and re-plans with wholeConversation: true', async () => {
  const plannerRequests = [];
  const env = createEnv({
    callHandler: async req => {
      if (req.user.includes('STRUCTURE MODE')) return { text: '[]' };
      if (req.user.includes('<numbered-draft>')) {
        plannerRequests.push(req);
        return {
          text: JSON.stringify({
            blocks: [{ id: 'b1', kind: 'related', heading: 'Older', summary: req.system.includes('WHOLE SOURCE') ? 'Whole conv summary.' : 'Local summary.', ranges: [[1, 1]], glue: [] }],
            omit: [],
            feedback: null,
          }),
        };
      }
      return { text: 'ok' };
    },
  });

  env.ctx.opcReply.open({ star: { key: 'item:claude:mgr-90@m1' }, archived: false, who: 'assistant', text: 'Old turn' });
  const ta = env.doc.body.querySelector('.opc-note-text');
  ta.value = 'Answering old manager.';
  ta.fire('input');
  env.timers.advance(1600);
  await env.comp.settled();
  assert.equal(plannerRequests.length, 1);
  assert.ok(!plannerRequests[0].system.includes('WHOLE SOURCE'));

  // Toggle older Manager switch -> invalidates plan & re-plans with wholeConversation (no <previous-plan> reuse!)
  env.doc.body.querySelector('.opc-reply-destination-switch').click();
  await env.comp.settled();
  assert.equal(plannerRequests.length, 2);
  assert.ok(plannerRequests[1].system.includes('WHOLE SOURCE'));
  assert.ok(!plannerRequests[1].user.includes('<previous-plan>'));
  assert.equal(env.ctx.opcReply.reply('item:claude:mgr-90@m1').plan.blocks[0].summary, 'Whole conv summary.');
});

test('Reload restores words, planned pills and selection with ZERO automatic LLM calls', async () => {
  const storageMap = new Map();
  const env1 = createEnv({
    storageMap,
    callHandler: async req => {
      if (req.user.includes('STRUCTURE MODE')) return { text: '[]' };
      return {
        text: JSON.stringify({
          blocks: [
            { id: 'b1', kind: 'related', heading: 'Topic 1', summary: 'Sum 1.', ranges: [[1, 1]], glue: [] },
            { id: 'b2', kind: 'words', heading: 'Topic 2', ranges: [[2, 2]], glue: [] },
          ],
          omit: [],
          feedback: null,
        }),
      };
    },
  });
  env1.ctx.opcReply.open({ star: { key: 'item:claude:mgr-100@m4' }, archived: false, who: 'assistant', text: 'Turn' });
  const ta = env1.doc.body.querySelector('.opc-note-text');
  ta.value = 'Point one.\nPoint two.';
  ta.fire('input');
  env1.timers.advance(1600);
  await env1.comp.settled();
  env1.doc.body.querySelectorAll('.opc-plan-pill')[1].fire('contextmenu');
  env1.ctx.opcReply.close();

  // Simulated reload into fresh realm reading same localStorage
  const env2 = createEnv({ storageMap });
  env2.ctx.opcReply.open({ star: { key: 'item:claude:mgr-100@m4' }, archived: false, who: 'assistant', text: 'Turn' });
  await env2.comp.settled();
  assert.equal(env2.llmCalls.length, 0);
  const pills = env2.doc.body.querySelectorAll('.opc-plan-pill');
  assert.equal(pills.length, 2);
  assert.equal(pills[0].dataset.selected, 'true');
  assert.equal(pills[1].dataset.selected, 'false');
  assert.equal(env2.doc.body.querySelector('.opc-note-text').value, 'Point one.\nPoint two.');
});

test('Chat-turn Note uses shared Two-Box UI and deterministic mark_note_parts; Session & Plain notes stay untouched', async () => {
  const env = createEnv({
    callHandler: async req => {
      if (req.user.includes('STRUCTURE MODE')) return { text: '[]' };
      if (req.user.includes('<numbered-draft>')) {
        return {
          text: JSON.stringify({
            blocks: [
              { id: 'b1', kind: 'related', heading: 'Planner fix', summary: 'Uses line ranges instead of rewriting.', ranges: [[1, 1]], glue: [] },
              { id: 'b2', kind: 'words', heading: 'Follow-up', ranges: [[2, 2]], glue: [] },
            ],
            omit: [],
            feedback: null,
          }),
        };
      }
      return { text: 'ok' };
    },
  });

  // 1. Chat-turn note (context.item): Two-Box UI, ONLY 2 controls, deterministic mark_note_parts
  env.ctx.opcNoteEditor.open({
    title: '📝 Note · Assistant',
    subtitle: 'Manager-Session-100',
    key: 'item:claude:mgr-100@m5',
    text: '',
    base: '',
    context: { item: 'item:claude:mgr-100@m5' },
    message: { text: 'Assistant message body.' },
    save: env.noteSave,
  });
  let layer = env.doc.body.querySelector('.opc-note-editor');
  assert.ok(layer.classList.contains('opc-two-box'));
  assert.equal(layer.querySelector('.opc-note-writer'), null);
  assert.equal(layer.querySelector('.opc-note-ras'), null);
  assert.equal(layer.querySelector('.opc-note-refine'), null);
  assert.equal(layer.querySelector('.opc-note-after'), null);

  const ta = layer.querySelector('.opc-note-text');
  ta.value = 'Great idea.\nRemember to test mobile.';
  ta.fire('input');
  env.timers.advance(1600);
  await env.comp.settled();
  assert.equal(layer.querySelectorAll('.opc-plan-pill').length, 2);
  assert.equal(layer.querySelector('.opc-note-save').textContent, 'Save · 2');

  layer.querySelector('.opc-note-save').click();
  await env.comp.settled();
  assert.equal(env.savedNotes.length, 1);
  const saved = env.savedNotes[0];
  assert.equal(saved.capture.parts.map(p => p.text).join(''), saved.text);
  assert.ok(saved.text.includes('**Topic summary:**\n### Planner fix\nUses line ranges instead of rewriting.'));
  assert.ok(saved.text.includes('Great idea.'));
  assert.ok(saved.text.includes('Remember to test mobile.'));
  assert.equal(saved.capture.base, '');
  assert.ok(saved.capture.operationId);

  // 2. Session note (context.session): UNTOUCHED legacy UI (keeps Short/Full, RA&S, Refine, After ---)
  env.ctx.opcNoteEditor.open({
    title: '📝 Session note',
    key: 'session:claude:mgr-100',
    text: 'Existing session note.',
    base: 'Existing session note.',
    context: { session: 'session:claude:mgr-100', title: 'Manager-Session-100' },
    save: env.noteSave,
  });
  layer = env.doc.body.querySelector('.opc-note-editor');
  assert.equal(layer.classList.contains('opc-two-box'), false);
  assert.ok(layer.querySelector('.opc-note-write'));
  assert.ok(layer.querySelector('.opc-note-write-full'));
  assert.ok(layer.querySelector('.opc-note-ras'));
  assert.ok(layer.querySelector('.opc-note-refine'));
  assert.ok(layer.querySelector('.opc-note-after'));
  assert.equal(layer.querySelector('.opc-plan-pills'), null);
  env.ctx.opcNoteEditor.close();

  // 3. Plain note (context: null): UNTOUCHED legacy UI
  env.ctx.opcNoteEditor.open({
    title: '📝 Plain note',
    key: 'plain:1',
    text: '',
    base: '',
    context: null,
    save: env.noteSave,
  });
  layer = env.doc.body.querySelector('.opc-note-editor');
  assert.equal(layer.classList.contains('opc-two-box'), false);
  assert.ok(layer.querySelector('.opc-note-refine'));
  assert.ok(layer.querySelector('.opc-note-ras'));
  assert.equal(layer.querySelector('.opc-plan-pills'), null);
  env.ctx.opcNoteEditor.close();
});

test('Before any planner pass runs, Two-Box keeps pill strip and preview hidden (no pre-plan dummy pill) while Send/Save stays enabled', async () => {
  const env = createEnv({
    sheet: true,
    callHandler: async req => {
      if (req.user.includes('STRUCTURE MODE')) return { text: '[]' };
      return {
        text: JSON.stringify({
          blocks: [{ id: 'b1', kind: 'words', heading: 'Direct reply', ranges: [[1, 1]], glue: [] }],
          omit: [],
          feedback: null,
        }),
      };
    },
  });

  // Reply: typing before any plan renders zero pills and keeps strip + preview hidden, Send enabled
  env.ctx.opcReply.open({ star: { key: 'item:claude:mgr-100@preplan' }, archived: false, who: 'assistant', text: 'Turn' });
  let layer = env.doc.body.querySelector('.opc-note-editor');
  let ta = layer.querySelector('.opc-note-text');
  ta.value = 'what I am saying';
  ta.fire('input');
  assert.equal(layer.querySelector('.opc-plan-pills').hidden, true);
  assert.equal(layer.querySelector('.opc-plan-preview').hidden, true);
  assert.equal(layer.querySelectorAll('.opc-plan-pill').length, 0);
  assert.equal(layer.querySelector('.opc-note-save').disabled, false);
  assert.equal(layer.querySelector('.opc-note-save').textContent, 'Send');

  // Once debounce triggers the real planner pass, pill strip and preview appear
  env.timers.advance(1600);
  await env.comp.settled();
  assert.equal(layer.querySelector('.opc-plan-pills').hidden, false);
  assert.equal(layer.querySelector('.opc-plan-preview').hidden, false);
  assert.equal(layer.querySelectorAll('.opc-plan-pill').length, 1);
  assert.equal(layer.querySelector('.opc-note-save').textContent, 'Send · 1');
  env.ctx.opcReply.close();

  // Chat-turn note: same invariant before any plan runs
  env.ctx.opcNoteEditor.open({
    title: '📝 Note',
    key: 'item:claude:mgr-100@preplan-note',
    text: '',
    base: '',
    context: { item: 'item:claude:mgr-100@preplan-note' },
    message: { text: 'Message body.' },
    save: env.noteSave,
  });
  layer = env.doc.body.querySelector('.opc-note-editor');
  ta = layer.querySelector('.opc-note-text');
  ta.value = 'Draft note words';
  ta.fire('input');
  assert.equal(layer.querySelector('.opc-plan-pills').hidden, true);
  assert.equal(layer.querySelector('.opc-plan-preview').hidden, true);
  assert.equal(layer.querySelectorAll('.opc-plan-pill').length, 0);
  assert.equal(layer.querySelector('.opc-note-save').disabled, false);
  assert.equal(layer.querySelector('.opc-note-save').textContent, 'Save');
  env.ctx.opcNoteEditor.close();
});
