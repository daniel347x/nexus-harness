const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../tool-inspect.js'), 'utf8');
const ENDPOINT = 'http://127.0.0.1:9911/api/tool-selection';

class Element {
  constructor(className = '') {
    this.className = className; this.children = []; this.dataset = {}; this.listeners = {};
    this.textContent = ''; this.title = ''; this.isConnected = true;
    this.classList = { contains: value => this.className.split(' ').includes(value) };
  }
  insertBefore(element, before) {
    const index = before ? this.children.indexOf(before) : this.children.length;
    this.children.splice(index, 0, element); element.parentElement = this;
  }
  get nextSibling() { return this.parentElement?.children[this.parentElement.children.indexOf(this) + 1] || null; }
  addEventListener(name, fn) { this.listeners[name] = fn; }
  setAttribute(name, value) { this[name] = value; }
  closest(selector) {
    return this.classList.contains(selector.slice(1)) ? this : this.parentElement?.closest(selector) || null;
  }
  querySelector(selector) {
    for (const child of this.children) {
      if (child.classList.contains(selector.slice(1))) return child;
      const descendant = child.querySelector(selector);
      if (descendant) return descendant;
    }
    return null;
  }
  click() {
    if (this.disabled) return;
    const event = { currentTarget: this, stopPropagation() { this.stopped = true; } };
    this.listeners.click?.(event);
    return event;
  }
}

function row(partId = 'part', messageId = 'message', sessionId = 'session', instanceId = 'instance') {
  const r = new Element('tool-call'), header = new Element('tool-call-header');
  r.dataset = { partId, messageId, sessionId, instanceId };
  r.insertBefore(header, null);
  header.insertBefore(new Element('tool-call-header-toggle'), null);
  header.insertBefore(new Element('native-action'), null);
  r.header = header;
  r.output = '<img src=x onerror=alert(1)>\n' + 'literal full output\n'.repeat(2000);
  return r;
}

function records({ instanceId = 'instance', sessionId = 'session', messageId = 'message', partId = 'part' } = {}) {
  return {
    workspace: { id: instanceId, proxyPath: `/workspaces/${encodeURIComponent(instanceId)}/instance`, name: 'Fixture workspace' },
    session: { data: { id: sessionId, title: 'Fixture session', time: { created: 101 }, location: { directory: '/local/project' } } },
    message: { data: { id: messageId, time: { created: 202 }, content: [{ id: partId, type: 'tool', name: 'bash', callID: 'call',
      state: { input: { command: '<img src=x>' }, output: 'unsafe'.repeat(4000) } }] } },
  };
}

function json(value, headers) {
  return new Response(JSON.stringify(value), { headers });
}

function harness(rows = [row()], fetcher, origin = 'http://127.0.0.1:9899') {
  const requests = [], timers = new Map();
  let serial = 0, observer, now = 1000;
  const document = { hidden: false, documentElement: {}, querySelectorAll: () => rows,
    createElement: () => new Element(), addEventListener() {} };
  const context = { document, location: { origin }, crypto: { randomUUID: () => 'fixture-selector' },
    Date: { now: () => now }, TextDecoder, AbortController,
    setTimeout: (fn, delay) => { const id = ++serial; timers.set(id, { fn, delay }); return id; },
    clearTimeout: id => timers.delete(id),
    MutationObserver: class { constructor(fn) { observer = fn; } observe() {} },
    fetch: async (url, options) => {
      requests.push({ url, options });
      if (fetcher) return fetcher(url, options, requests.length);
      if (url === ENDPOINT) return new Response('{}');
      const r = records(rows.find(r => url.includes(encodeURIComponent(r.dataset.messageId)))?.dataset || rows[0].dataset);
      return json(url.startsWith('/api/') ? r.workspace : url.includes('/message/') ? r.message : r.session);
    },
  };
  vm.runInNewContext(source, context);
  return { rows, requests, document, timers,
    mutate: () => observer?.(), now: value => { now = value; },
    posts: () => requests.filter(r => r.url === ENDPOINT).map(r => JSON.parse(r.options.body)),
    button: (index = 0) => rows[index].querySelector('.opc-tool-inspect'),
    async tick() {
      for (let i = 0; i < 8; i++) {
        for (const [id, t] of [...timers]) if (t.delay < 1000) { timers.delete(id); t.fn(); }
        await new Promise(resolve => setImmediate(resolve));
      }
    },
    expire() { for (const [id, t] of [...timers]) if (t.delay === 10000) { timers.delete(id); t.fn(); } },
  };
}

test('separate idempotent sibling, native actions intact, no relay on mounts or mutations', async () => {
  const h = harness(); await h.tick();
  const button = h.button(), toggle = h.rows[0].querySelector('.tool-call-header-toggle');
  assert.equal(button.parentElement, toggle.parentElement);
  assert.equal(toggle.nextSibling, button);
  assert.equal(button.type, 'button');
  let toggled = 0, copied = 0;
  toggle.addEventListener('click', () => toggled++);
  h.rows[0].querySelector('.native-action').addEventListener('click', () => copied++);
  toggle.click(); h.rows[0].querySelector('.native-action').click();
  assert.equal(toggled, 1); assert.equal(copied, 1);
  for (let i = 0; i < 5; i++) { h.mutate(); await h.tick(); }
  assert.equal(h.button(), button);
  h.rows.push(row('next')); h.rows[0] = row(); h.mutate(); await h.tick();
  assert.ok(h.button()); assert.ok(h.button(1));
  assert.equal(h.requests.length, 0);
});

test('deliberate click sends validated witness only, authenticated source and credential-free fixed relay', async () => {
  const h = harness(); await h.tick();
  const original = h.rows[0].output;
  assert.equal(h.button().click().stopped, true); await h.tick();
  assert.equal(h.posts().length, 1);
  assert.deepEqual(h.posts()[0], { origin: 'http://127.0.0.1:9899', instanceId: 'instance', sessionId: 'session',
    messageId: 'message', partId: 'part', selectorId: 'fixture-selector', sequence: 1, observedAt: 1000,
    workspaceName: 'Fixture workspace', sessionTitle: 'Fixture session', toolName: 'bash',
    association: { sessionCreated: 101, directory: '/local/project', messageCreated: 202, toolName: 'bash', callId: 'call' } });
  assert.equal(h.rows[0].output, original); assert.ok(original.length > 10000);
  assert.equal(h.button().textContent, 'Selected');
  assert.equal(h.requests.length, 4);
  for (const request of h.requests.slice(0, 3)) {
    assert.equal(request.options.credentials, 'include'); assert.equal(request.options.redirect, 'error');
    assert.equal(request.options.method, undefined);
  }
  const options = h.requests[3].options;
  assert.equal(options.method, 'POST'); assert.equal(options.headers['Content-Type'], 'text/plain');
  assert.equal(options.credentials, 'omit'); assert.ok(!options.body.includes('state'));
  for (let i = 0; i < 4; i++) { h.mutate(); await h.tick(); }
  assert.equal(h.requests.length, 4); // Successful click cannot reopen a subsequently closed inspector.
});

test('row reuse reads fresh click identity before a scan and resets old selected receipt', async () => {
  const r = row(), h = harness([r]); await h.tick();
  h.button().click(); await h.tick();
  r.dataset = { instanceId: 'i space', sessionId: 's/other', messageId: 'new-message', partId: 'new-part' };
  h.button().click(); await h.tick();
  assert.equal(h.posts()[1].instanceId, 'i space'); assert.equal(h.posts()[1].partId, 'new-part');
  assert.ok(h.requests.some(r => r.url === '/api/workspaces/i%20space'));
  assert.ok(h.requests.some(r => r.url.includes('/session/s%2Fother/message/new-message')));
  r.dataset.partId = 'third'; h.mutate(); await h.tick();
  assert.equal(h.button().textContent, 'Inspect'); assert.equal(h.posts().length, 2);
});

test('selector sequence and deliberate timestamp are monotonic even with wall-clock rollback', async () => {
  const h = harness(undefined, undefined, 'http://localhost:9899'); await h.tick();
  h.button().click(); await h.tick(); h.now(500); h.button().click(); await h.tick();
  assert.equal(h.posts()[1].observedAt, 1001); assert.equal(h.posts()[1].sequence, 2);
  assert.equal(h.posts()[1].selectorId, h.posts()[0].selectorId);
  assert.equal(h.posts()[1].origin, 'http://localhost:9899');
});

test('latest wins stale asynchronous preparation, one active preparation, intermediate clicks coalesce', async () => {
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  const r = row(), h = harness([r], async (url, options, count) => {
    if (count === 1) await gate; // Deliberately ignore abort, exercising generation guard.
    if (url === ENDPOINT) return new Response('{}');
    const data = records(r.dataset);
    return json(url.startsWith('/api/') ? data.workspace : url.includes('/message/') ? data.message : data.session);
  });
  await h.tick(); h.button().click(); await h.tick();
  r.dataset.partId = 'middle'; h.button().click();
  r.dataset.partId = 'last'; h.button().click(); await h.tick();
  assert.equal(h.requests.length, 1); assert.equal(h.posts().length, 0);
  release(); await h.tick();
  assert.equal(h.posts().length, 1); assert.equal(h.posts()[0].partId, 'last'); assert.equal(h.posts()[0].sequence, 3);
});

test('in-flight older POST finishes before latest POST, old success never becomes selected receipt', async () => {
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  let writes = 0;
  const r = row(), h = harness([r], async url => {
    if (url === ENDPOINT) { if (++writes === 1) await gate; return new Response('{}'); }
    const data = records(r.dataset);
    return json(url.startsWith('/api/') ? data.workspace : url.includes('/message/') ? data.message : data.session);
  });
  await h.tick(); h.button().click(); await h.tick();
  assert.equal(h.posts().length, 1);
  r.dataset.partId = 'last'; h.button().click(); await h.tick();
  assert.equal(h.posts().length, 1); assert.equal(h.button().textContent, 'Inspect…');
  release(); await h.tick();
  assert.deepEqual(h.posts().map(p => p.sequence), [1, 2]);
  assert.equal(h.posts()[1].partId, 'last'); assert.equal(h.button().textContent, 'Selected');
});

for (const origin of ['https://127.0.0.1:9899', 'http://evil:9899', 'http://127.0.0.1:9898', 'http://localhost.evil:9899']) {
  test(`unsupported origin does nothing: ${origin}`, async () => {
    const h = harness(undefined, undefined, origin); await h.tick();
    assert.equal(h.button(), null); assert.equal(h.requests.length, 0);
  });
}

for (const [name, mutate] of [
  ['wrong workspace ID', r => { r.workspace.id = 'other'; }],
  ['external proxy', r => { r.workspace.proxyPath = 'https://evil.example'; }],
  ['remote workspace', r => { r.workspace.type = 'remote'; }],
  ['wrong session ID', r => { r.session.data.id = 'other'; }],
  ['absent directory', r => { r.session.data.location = {}; }],
  ['nonnumeric session time', r => { r.session.data.time.created = '101'; }],
  ['negative session time', r => { r.session.data.time.created = -101; }],
  ['wrong message ID', r => { r.message.data.id = 'other'; }],
  ['wrong message session', r => { r.message.data.sessionID = 'ses_other'; }],
  ['absent message time', r => { delete r.message.data.time.created; }],
  ['fractional message time', r => { r.message.data.time.created = 202.5; }],
  ['wrong part type', r => { r.message.data.content[0].type = 'text'; }],
  ['duplicate part', r => { r.message.data.content.push(r.message.data.content[0]); }],
  ['missing tool name', r => { delete r.message.data.content[0].name; }],
  ['unsupported call ID', r => { r.message.data.content[0].callID = {}; }],
]) {
  test(`invalid witness reports bounded sourceError to pane, never identity-only: ${name}`, async () => {
    const data = records(); mutate(data);
    const h = harness(undefined, async url => url === ENDPOINT ? new Response('{}')
      : json(url.startsWith('/api/') ? data.workspace : url.includes('/message/') ? data.message : data.session));
    await h.tick(); h.button().click(); await h.tick();
    const payload = h.posts()[0];
    assert.equal(h.posts().length, 1); assert.ok(payload.sourceError.length < 240);
    assert.equal(payload.association, undefined); assert.equal(payload.partId, 'part');
    assert.equal(h.button().textContent, 'Source unavailable');
    assert.ok(h.requests.every(r => r.url.startsWith('/') || r.url === ENDPOINT));
  });
}

test('missing callID is explicit null and unavailable optional labels are harmless', async () => {
  const data = records(); delete data.message.data.content[0].callID; delete data.workspace.name; delete data.session.data.title;
  const h = harness(undefined, async url => url === ENDPOINT ? new Response('{}')
    : json(url.startsWith('/api/') ? data.workspace : url.includes('/message/') ? data.message : data.session));
  await h.tick(); h.button().click(); await h.tick();
  assert.equal(h.posts()[0].association.callId, null); assert.equal(h.posts()[0].sourceError, undefined);
});

test('source login/offline failures still post click; relay failures visibly fail and only a new click retries', async () => {
  let failed = true;
  const h = harness(undefined, async url => {
    if (url === ENDPOINT) { if (failed) throw new Error('offline'); return new Response('{}'); }
    return new Response('login', { status: 401 });
  });
  await h.tick(); h.button().click(); await h.tick();
  assert.equal(h.posts().length, 1); assert.match(h.posts()[0].sourceError, /401/);
  assert.equal(h.button().textContent, 'Inspect failed'); assert.match(h.button().title, /retry/);
  h.mutate(); await h.tick(); assert.equal(h.posts().length, 1);
  failed = false; h.button().click(); await h.tick();
  assert.equal(h.posts().length, 2); assert.equal(h.posts()[1].sequence, 2);
  assert.equal(h.button().textContent, 'Source unavailable');
});

for (const useHeader of [true, false]) {
  test(`source read 16 MiB bound enforced ${useHeader ? 'before body' : 'on chunked body'}`, async () => {
    let cancelled = false;
    const h = harness(undefined, async url => {
      if (url === ENDPOINT) return new Response('{}');
      return new Response(new ReadableStream({ start(c) { c.enqueue(new Uint8Array(16 * 1024 * 1024 + 1)); },
        cancel() { cancelled = true; } }), useHeader ? { headers: { 'content-length': String(16 * 1024 * 1024 + 1) } } : {});
    });
    await h.tick(); h.button().click(); await h.tick();
    assert.match(h.posts()[0].sourceError, /16 MiB/); assert.equal(h.requests.length, 2);
    assert.equal(cancelled, true);
  });
}

test('source timeout becomes sourceError and relay timeout is visible with no automatic retry', async () => {
  let blockPost = false;
  const h = harness(undefined, (url, options) => {
    if (url === ENDPOINT && !blockPost) return Promise.resolve(new Response('{}'));
    return new Promise((resolve, reject) => options.signal.addEventListener('abort', () => reject(new Error('timeout'))));
  });
  await h.tick(); h.button().click(); await h.tick(); h.expire(); await h.tick();
  assert.match(h.posts()[0].sourceError, /timed out/); assert.equal(h.button().textContent, 'Source unavailable');
  blockPost = true; h.button().click(); await h.tick(); h.expire(); await h.tick(); h.expire(); await h.tick();
  assert.equal(h.button().textContent, 'Inspect failed');
  const count = h.requests.length; h.mutate(); await h.tick(); assert.equal(h.requests.length, count);
});

test('empty identities disable rather than accidentally selecting, detached buttons do not relay', async () => {
  const h = harness(); await h.tick();
  h.rows[0].dataset.partId = ''; h.mutate(); await h.tick(); assert.equal(h.button().disabled, true);
  h.button().click(); await h.tick(); assert.equal(h.requests.length, 0);
  h.rows[0].dataset.partId = 'part'; h.mutate(); await h.tick();
  h.rows[0].isConnected = false; h.button().click(); await h.tick(); assert.equal(h.requests.length, 0);
});
