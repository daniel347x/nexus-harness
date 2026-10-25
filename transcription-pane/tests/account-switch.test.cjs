// The Claude account control, offline: a VM/DOM double of the actual static/account-switch.js.
// No fetch, no credentials, no real timer, no browser.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../static/account-switch.js'), 'utf8');
const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

test('a historical successful switch never overrides the current selected label', async () => {
  const app = boot({ body: accounts({ selected: 'personal', operation: operation('active', 'work') }) });
  await tick();
  assert.equal(app.ui.current.textContent, 'Personal');
  assert.equal(app.ui.status.textContent, 'Personal active');
});

function element(attrs = {}) {
  return {
    attrs: { ...attrs }, textContent: '', title: '', disabled: false, listeners: {},
    getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null; },
    setAttribute(name, value) { this.attrs[name] = String(value); },
    addEventListener(name, handler) { this.listeners[name] = handler; },
    classList: { toggle() {} },
  };
}

function panel() {
  const current = element();
  const identity = element();
  const status = element();
  const personal = element({ 'data-account': 'personal' });
  const work = element({ 'data-account': 'work' });
  const buttons = [personal, work];
  const parts = {
    '[data-account-current]': current,
    '[data-account-identity]': identity,
    '[data-account-status]': status,
  };
  const root = {
    attrs: {},
    querySelector(selector) { return parts[selector] || null; },
    querySelectorAll(selector) { return selector === 'button[data-account]' ? buttons : []; },
    setAttribute(name, value) { this.attrs[name] = String(value); },
    getAttribute(name) { return this.attrs[name] ?? null; },
  };
  return { root, current, identity, status, personal, work, buttons };
}

function accounts({ selected = 'personal', epoch = 4, available = true, installed = true, operation = null, error = null } = {}) {
  return {
    schemaVersion: 1, backend: 'claude-accounts', status: available ? 'ready' : 'unavailable',
    installed, available, labels: ['personal', 'work'],
    selected: available ? { label: selected, epoch, identity: { email: selected + '@example.test', plan: 'max' } } : null,
    accounts: [
      { label: 'personal', enrolled: true, identity: { email: 'personal@example.test', plan: 'max' }, active: selected === 'personal' },
      { label: 'work', enrolled: true, identity: { email: 'work@example.test', plan: 'max' }, active: selected === 'work' },
    ],
    operation, error,
  };
}

function operation(phase, account = 'work', detail = '') {
  return { id: 'op-1', account, fromAccount: 'personal', phase, detail,
    startedAt: 1, updatedAt: 2, finishedAt: phase === 'active' ? 3 : null, durationSeconds: 2 };
}

function boot({ routes, storage = new Map(), body = accounts() } = {}) {
  const ui = panel();
  const requests = [], events = [], timers = [];
  let nextTimer = 1;
  const replies = routes ? [...routes] : [];
  const document = {
    readyState: 'complete',
    querySelectorAll(selector) { return selector === '[data-oc-accounts]' ? [ui.root] : []; },
    querySelector() { return null; },
    addEventListener() {},
    dispatchEvent(event) { events.push(event); return true; },
  };
  const sessionStorage = {
    getItem: (key) => (storage.has(key) ? storage.get(key) : null),
    setItem: (key, value) => storage.set(key, String(value)),
    removeItem: (key) => storage.delete(key),
  };
  const context = {
    window: { crypto: { randomUUID: () => 'op-1' } },
    document,
    sessionStorage,
    CustomEvent: function CustomEvent(type, init) { this.type = type; this.detail = init && init.detail; },
    fetch: async (url, options) => {
      requests.push({ url, method: (options && options.method) || 'GET',
        body: options && options.body ? JSON.parse(options.body) : null });
      const next = replies.shift();
      const answer = typeof next === 'function' ? next(url, options) : next;
      if (answer instanceof Error) throw answer;
      const reply = answer || { status: 200, body: body };
      return { ok: reply.status >= 200 && reply.status < 300, status: reply.status, json: async () => reply.body };
    },
    setTimeout: (fn, ms) => { const id = nextTimer++; timers.push({ id, fn, ms }); return id; },
    clearTimeout: (id) => {
      const index = timers.findIndex((entry) => entry && entry.id === id);
      if (index !== -1) timers[index] = null;
    },
  };
  vm.createContext(context);
  vm.runInContext(source, context);
  return { ui, requests, events, storage, timers, api: context.window.OCAccounts,
    // The control's 2 s switch poll only: the 60 s idle refresh never runs in these tests.
    fire: async (maxMs = 5000) => {
      const index = timers.findIndex((entry) => entry && entry.ms <= maxMs);
      const entry = index === -1 ? null : timers.splice(index, 1)[0];
      if (entry) await entry.fn();
      await tick();
    } };
}

test('the mount paints the signed-in account and enables the other label', async () => {
  const page = boot();
  await tick();
  assert.equal(page.ui.current.textContent, 'Personal');
  assert.equal(page.ui.identity.textContent, 'personal@example.test · max');
  assert.equal(page.ui.personal.getAttribute('aria-pressed'), 'true');
  assert.equal(page.ui.work.getAttribute('aria-pressed'), 'false');
  assert.equal(page.ui.personal.disabled, true, 'the active account has nothing to switch to');
  assert.equal(page.ui.work.disabled, false);
  assert.equal(page.ui.status.textContent, '');
});

test('a tap posts the label and the operation id only, and paints waiting → switching → active', async () => {
  const page = boot({ routes: [
    { status: 200, body: accounts() },
    { status: 202, body: { schemaVersion: 1, backend: 'claude-accounts', operation: operation('waiting') } },
    { status: 200, body: { status: 'operation', operation: operation('switching') } },
    { status: 200, body: { status: 'operation', operation: operation('active') } },
    { status: 200, body: accounts({ selected: 'work', epoch: 5, operation: operation('active') }) },
  ] });
  await tick();
  page.ui.work.listeners.click();
  await tick();
  const post = page.requests.find((request) => request.method === 'POST');
  assert.deepEqual(post.body, { schemaVersion: 1, backend: 'claude', account: 'work', operationId: 'op-1' });
  assert.deepEqual(Object.keys(post.body).sort(), ['account', 'backend', 'operationId', 'schemaVersion']);
  assert.equal(page.ui.personal.disabled, true);
  assert.equal(page.ui.work.disabled, true);
  assert.match(page.ui.status.textContent, /waiting for work to settle/);

  await page.fire();
  assert.match(page.ui.status.textContent, /switching to Work/);
  await page.fire();
  assert.equal(page.ui.status.textContent, 'Work active');
  assert.equal(page.events.at(-1).type, 'oc-account-switch');
  assert.equal(page.events.at(-1).detail.phase, 'active');
  assert.equal(page.events.at(-1).detail.account, 'work');
  assert.equal(page.storage.has('pane_claude_account_switch_v1'), false);
  assert.equal(page.ui.work.getAttribute('aria-pressed'), 'true');
});

test('a lost POST reply polls the same operation instead of posting twice', async () => {
  const page = boot({ routes: [
    { status: 200, body: accounts() },
    new Error('socket closed'),
    { status: 200, body: { status: 'operation', operation: operation('active') } },
    { status: 200, body: accounts({ selected: 'work', epoch: 5 }) },
  ] });
  await tick();
  page.ui.work.listeners.click();
  await tick();
  const posts = page.requests.filter((request) => request.method === 'POST');
  assert.equal(posts.length, 1);
  const poll = page.requests.find((request) => request.url.includes('operationId='));
  assert.match(poll.url, /operationId=op-1$/);
  await tick();
  assert.equal(page.ui.status.textContent, 'Work active');
});

test('a reload reads the operation its tab remembered instead of posting again', async () => {
  const storage = new Map([['pane_claude_account_switch_v1', JSON.stringify({ id: 'op-1' })]]);
  const page = boot({ storage, routes: [
    { status: 200, body: accounts() },
    { status: 200, body: { status: 'operation', operation: operation('switching') } },
  ] });
  await tick();
  assert.equal(page.requests.filter((request) => request.method === 'POST').length, 0);
  assert.equal(page.requests.at(-1).url, '/api/claude/account-switch?operationId=op-1');
  assert.match(page.ui.status.textContent, /switching to Work/);
});

test('an unavailable selector disables both buttons and says why', async () => {
  const page = boot({ routes: [
    { status: 200, body: accounts({ available: false, installed: false, error: 'the claude_accounts command is not installed in this checkout' }) },
  ] });
  await tick();
  assert.equal(page.ui.personal.disabled, true);
  assert.equal(page.ui.work.disabled, true);
  assert.equal(page.ui.current.textContent, '—');
  assert.match(page.ui.status.textContent, /not installed/);
  assert.equal(page.ui.root.getAttribute('data-phase'), 'unavailable');
});

test('before the one-time enrollment it says how to enrol, and starts nothing', async () => {
  const page = boot({ routes: [{ status: 200, body: {
    schemaVersion: 1, backend: 'claude-accounts', status: 'ready', installed: true, available: true,
    labels: ['personal', 'work'], selected: { label: 'default', epoch: 0, identity: { email: 'dan@example.test', plan: 'max' } },
    accounts: [{ label: 'default', enrolled: true, identity: { email: 'dan@example.test', plan: 'max' }, active: true }],
    operation: null, error: null } }] });
  await tick();
  assert.equal(page.ui.current.textContent, 'Default');
  assert.equal(page.ui.personal.disabled, true);
  assert.equal(page.ui.work.disabled, true);
  assert.match(page.ui.status.textContent, /enroll work/);
  assert.equal(page.ui.root.getAttribute('data-phase'), 'unconfigured');
  assert.equal(page.requests.filter((request) => request.method === 'POST').length, 0);
});

test('a refused switch says nothing was signalled', async () => {
  const page = boot({ routes: [
    { status: 200, body: accounts() },
    { status: 202, body: { operation: operation('waiting') } },
    { status: 200, body: { operation: operation('refused', 'work',
      'the host stayed busy and nothing was signalled; personal is still active') } },
    { status: 200, body: accounts() },
  ] });
  await tick();
  page.ui.work.listeners.click();
  await tick();
  await page.fire();
  assert.match(page.ui.status.textContent, /nothing was signalled/);
  assert.equal(page.ui.personal.getAttribute('aria-pressed'), 'true');
  assert.equal(page.ui.root.getAttribute('data-phase'), 'refused');
  assert.equal(page.storage.has('pane_claude_account_switch_v1'), false);
});
