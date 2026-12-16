// The Claude account control and the stateless Claude sign-in renewal surface, offline: a VM/DOM double of the
// actual static/account-switch.js and static/claude-renewal.js. No fetch, credentials, real timer or browser.
const assert = require('node:assert/strict');
const { randomUUID } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../static/account-switch.js'), 'utf8');
const renewalFile = path.join(__dirname, '../static/claude-renewal.js');
const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

function element(attrs = {}) {
  const styles = new Map();
  return {
    attrs: { ...attrs }, textContent: '', title: '', disabled: false, hidden: false, listeners: {}, children: [], className: '',
    style: { setProperty(name, value) { styles.set(name, String(value)); }, getPropertyValue(name) { return styles.get(name) ?? ''; } },
    getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null; },
    setAttribute(name, value) { this.attrs[name] = String(value); },
    removeAttribute(name) { delete this.attrs[name]; delete this[name]; },
    addEventListener(name, handler) { this.listeners[name] = handler; },
    append(...nodes) { this.children.push(...nodes); },
    appendChild(node) { this.children.push(node); node.parentNode = this; return node; },
    insertBefore(node, before) { const at=this.children.indexOf(before); this.children.splice(at < 0 ? this.children.length : at,0,node); node.parentNode=this; },
    replaceChildren(...nodes) { this.children = nodes; },
    get outerHTML() { return this.className + this.textContent + this.children.map(n=>n.outerHTML).join(''); },
    classList: { values: new Set(), toggle(name, on) { if(on)this.values.add(name);else this.values.delete(name); }, contains(name) { return this.values.has(name); } },
  };
}

function panel() {
  const current = element(), identity = element(), status = element();
  const personal = element({ 'data-account': 'personal' });
  const work = element({ 'data-account': 'work' });
  const buttons = [personal, work];
  const buttonRow = element();
  personal.parentNode = buttonRow; work.parentNode = buttonRow;
  buttonRow.appendChild = function (node) { this.children.push(node); buttons.push(node); node.parentNode = this; return node; };
  const viewing = element(), switchButton = element(), cancel = element(), quotas = element(), quotaStatus = element(), refresh = element();
  const renewalControls = element();
  const neonRowsHost = element();
  const neon = {
    attrs: {},
    querySelector(selector) { return selector === '[data-neon-rows]' ? neonRowsHost : null; },
    setAttribute(name, value) { this.attrs[name] = String(value); },
  };
  switchButton.parentNode = buttonRow;
  const parts = {
    '[data-account-current]': current,
    '[data-account-identity]': identity,
    '[data-account-status]': status,
    '[data-account-viewing]': viewing,
    '[data-account-switch]': switchButton,
    '[data-account-cancel]': cancel,
    '[data-account-quotas]': quotas,
    '[data-account-quota-status]': quotaStatus,
    '[data-account-refresh]': refresh,
    '[data-account-renewal-controls]': renewalControls,
  };
  const root = {
    attrs: {},
    querySelector(selector) { return parts[selector] || null; },
    querySelectorAll(selector) { return selector === 'button[data-account]' ? buttons : []; },
    setAttribute(name, value) { this.attrs[name] = String(value); },
    getAttribute(name) { return this.attrs[name] ?? null; },
  };
  return { root, current, identity, status, personal, work, buttons, buttonRow, viewing, switchButton, cancel, quotas, quotaStatus,
    refresh, renewalControls, header: element(), neon, neonRows: neonRowsHost };
}

function accounts({ selected = 'personal', epoch = 4, available = true, installed = true, operation = null, error = null,
  third = false } = {}) {
  const rows = [
    { label: 'personal', enrolled: true, identity: { email: 'personal@example.test', plan: 'max' }, active: selected === 'personal' },
    { label: 'work', enrolled: true, identity: { email: 'work@example.test', plan: 'max' }, active: selected === 'work' },
  ];
  if (third) rows.push({ label: 'third', enrolled: true, identity: { email: 'third@example.test', plan: 'max' }, active: selected === 'third' });
  return {
    schemaVersion: 1, backend: 'claude-accounts', status: available ? 'ready' : 'unavailable',
    installed, available, labels: third ? ['personal', 'work', 'third'] : ['personal', 'work'],
    selected: available ? { label: selected, epoch, identity: { email: selected + '@example.test', plan: 'max' } } : null,
    accounts: rows,
    operation, error,
  };
}

function operation(phase, account = 'work', detail = '') {
  return { id: 'op-1', account, fromAccount: 'personal', phase, detail,
    startedAt: 1, updatedAt: 2, finishedAt: phase === 'active' ? 3 : null, durationSeconds: 2, canCancel: phase === 'waiting' };
}

function quota(label, percent = label === 'work' ? 12 : 76) {
  return { schemaVersion: 1, backend: 'usage', now: Date.now()/1000, ageSeconds: 120, refreshing: false,
    claude: { ok:true, account:{label}, windows:[{kind:'weekly_all',label:'weekly',percent,resets_at:Date.now()/1000+7200},
      {kind:'weekly_scoped',label:'Fable weekly',percent:56,resets_at:Date.now()/1000+172800}] } };
}

const meterNow = 1800000000;
function quotaLimited(label) {
  const now = Date.now()/1000;
  return { schemaVersion: 1, backend: 'usage', now, ageSeconds: 700, refreshing: false, retryAt: now + 600,
    claude: { ok:false, stale:true, rate_limited:true, retry_at: now + 600, observed_at: now - 700,
      note:'Claude quota refresh is waiting for the provider\'s retry time; last reading kept.',
      error:'usage endpoint: HTTP 429', account:{label},
      windows:[{kind:'weekly_all',label:'weekly',percent:88,resets_at:now+3600},{kind:'weekly_scoped',label:'Fable weekly',percent:12,resets_at:now+86400}] } };
}

function quotaNoGood(label) {
  const now = Date.now()/1000;
  return { schemaVersion: 1, backend: 'usage', now, ageSeconds: null, refreshing: false, retryAt: now + 600,
    claude: { ok:false, stale:false, rate_limited:true, retry_at: now + 600,
      note:'Claude quota refresh is waiting for the provider\'s retry time. No reading yet.',
      error:'usage endpoint: HTTP 429', account:{label} } };
}

function boot({ routes, storage = new Map(), body = accounts(), quotaRoute, statusRoute, renewalRoute, clock } = {}) {
  const ui = panel();
  const requests = [], events = [], timers = [], docListeners = {};
  let nextTimer = 1;
  const replies = routes ? [...routes] : [];
  const document = {
    readyState: 'complete',
    hidden: false,
    querySelectorAll(selector) { return selector === '[data-oc-accounts]' ? [ui.root] : []; },
    querySelector(selector) {
      if (selector === '[data-neon-accounts]') return ui.neon;
      return renewalRoute && selector === '[data-claude-login-header]' ? ui.header : null;
    },
    createElement() { return element(); },
    addEventListener(type, fn) { (docListeners[type] ||= []).push(fn); },
    dispatchEvent(event) { events.push(event); return true; },
    fire(type, event = {}) { for (const fn of docListeners[type] || []) fn(event); },
  };
  const storageApi = {
    getItem: (key) => (storage.has(key) ? storage.get(key) : null),
    setItem: (key, value) => storage.set(key, String(value)),
    removeItem: (key) => storage.delete(key),
  };
  const context = {
    window: { crypto: { randomUUID: renewalRoute ? randomUUID : () => 'op-1' }, addEventListener() {} },
    Date: clock ? class extends Date { static now() { return clock.now; } } : Date,
    document,
    sessionStorage: storageApi,
    CustomEvent: function CustomEvent(type, init) { this.type = type; this.detail = init && init.detail; },
    fetch: async (url, options) => {
      const payload = options?.body ? JSON.parse(options.body) : null;
      const safeBody = payload && Object.fromEntries(Object.entries(payload).filter(([name]) => name !== 'code'));
      requests.push({ url, method: options?.method || 'GET', body: safeBody });
      if (url.startsWith('/api/usage')) {
        const label = new URL(url, 'http://fixture').searchParams.get('account');
        const reply = quotaRoute ? await quotaRoute(label, url) : {status:200,body:quota(label)};
        return {ok:reply.status===200,status:reply.status,json:async()=>reply.body};
      }
      const next = replies.shift();
      const answer = url === '/api/claude/account-renewal' && renewalRoute ? await renewalRoute(payload) :
        url.startsWith('/api/claude/accounts') && statusRoute ? await statusRoute(url) :
        await (typeof next === 'function' ? next(url, options) : next);
      if (answer instanceof Error) throw answer;
      const reply = answer || { status: 200, body: body };
      return { ok: reply.status >= 200 && reply.status < 300, status: reply.status, json: async () => reply.body };
    },
    setTimeout: (fn, ms, ...args) => { const id = nextTimer++; timers.push({ id, fn: () => fn(...args), ms }); return id; },
    clearTimeout: (id) => {
      const index = timers.findIndex((entry) => entry && entry.id === id);
      if (index !== -1) timers[index] = null;
    },
  };
  vm.createContext(context);
  if (renewalRoute && fs.existsSync(renewalFile)) vm.runInContext(fs.readFileSync(renewalFile, 'utf8'), context);
  vm.runInContext(source, context);
  return { ui, requests, events, storage, timers, document, api: context.window.OCAccounts,
    fire: async (maxMs = 5000) => {
      const index = timers.findIndex((entry) => entry && entry.ms <= maxMs);
      const entry = index === -1 ? null : timers.splice(index, 1)[0];
      if (entry) await entry.fn();
      await tick(); await tick();
    } };
}

const EARLY = Date.parse('2027-06-01T12:30:00Z');
const DAY = 24 * 60 * 60 * 1000;
const LEAD = 3 * DAY;
const RUNBOOK = 'https://workflowy.com/#/a1b2c3d4e5f6';
const AUTH_LINK = 'https://claude.com/cai/oauth/authorize?code=true&state=fixture';

test('default-only Use posts one default request and follows the public readback', async () => {
  const page=boot({routes:[
    {status:200,body:accounts()},
    {status:200,body:{action:'default_only',changed:true}},
    {status:200,body:accounts({selected:'work'})},
  ]});
  await tick();
  const control=page.api.get(page.ui.root);
  await control.use('work');
  const posts=page.requests.filter(r=>r.method==='POST');
  assert.equal(posts.length,1);
  assert.equal(posts[0].url,'/api/claude/account-default');
  assert.deepEqual(posts[0].body,{schemaVersion:1,backend:'claude',account:'work'});
  assert.equal(page.ui.current.textContent,'Work');
  assert.equal(page.ui.work.getAttribute('data-active'),'true');
  assert.equal(page.ui.personal.getAttribute('data-active'),'false');
  assert.equal(page.storage.size,0,'no browser memory is written');
});

test('a late pre-choice status cannot undo the new default ring', async () => {
  let oldReply;
  const page=boot({routes:[{status:200,body:accounts()},
    () => new Promise(resolve => { oldReply=resolve; }),
    {status:200,body:{action:'default_only',changed:true}},
    {status:200,body:accounts({selected:'work',epoch:5})}]});
  await tick();
  const control=page.api.get(page.ui.root), older=control.refresh(false);
  await tick();
  await control.use('work');
  assert.equal(page.ui.current.textContent,'Work');
  oldReply({status:200,body:accounts({selected:'personal',epoch:4})});
  await older;
  assert.equal(page.ui.current.textContent,'Work');
  assert.equal(page.requests.filter(r=>r.method==='POST').length,1);
});

test('Neon room-left rows are read-only and come from an already-fetched usage response', async () => {
  const now = 1800000000;
  const neon = { accounts: [
    { id: 'neon:personal', provider: 'neon', ok: true, status: 'ok', stale: false, source: 'agy usage --json',
      observed_at: now - 900, age_seconds: 900, error: null,
      account: { label: 'personal', identity: 'personal@example.test', active: true, binding: 'operator label', plan: 'Ultra $200 (assumed)' },
      windows: [{ id: 'weekly', label: 'weekly', kind: 'weekly', unit: 'usd', used: 12, limit: 20, remaining: 8,
        percent_used: 40, resets_at: now + 7200, reset_semantics: 'timestamp', scope: 'product', model: null },
        { id: '5h', label: '5h', kind: 'rolling_5h', unit: 'percent', used: null, limit: 100, remaining: null,
          percent_used: null, resets_at: now - 600, reset_semantics: 'timestamp', scope: 'account', model: null }],
      provider_data: { measurement: 'native', observation_state: 'current', expired_windows: ['5h'],
        observed_windows: [{ id: 'weekly', label: 'weekly', kind: 'weekly', unit: 'usd', used: 12, limit: 20,
          remaining: 8, percent_used: 40, resets_at: now + 7200, reset_semantics: 'timestamp', scope: 'product', model: null },
          { id: '5h', label: '5h', kind: 'rolling_5h', unit: 'percent', used: 20, limit: 100, remaining: 80,
            percent_used: 20, resets_at: now - 600, reset_semantics: 'timestamp', scope: 'account', model: null }],
        next_read_at: now + 2700, manual_reading: null, reset_sources: { weekly: 'native quota read' },
        attribution: { kind: 'operator_declared', label: 'personal', declared_at: now - 86400, identity: null } } },
    { id: 'neon:host', provider: 'neon', ok: true, status: 'ok', stale: false, source: 'local usage estimate',
      observed_at: now - 3600, age_seconds: 3600, error: null,
      account: { label: 'host', identity: null, active: null, binding: 'Account identity unknown', plan: 'Ultra $200 (assumed)' },
      windows: [{ id: 'five_hour', label: 'five_hour (estimated)', kind: 'rolling_5h', unit: 'usd', used: 9, limit: 20,
        remaining: 11, percent_used: 45, resets_at: now + 1800, reset_semantics: 'timestamp', scope: 'product', model: null }],
      provider_data: { measurement: 'pooled_estimate', observation_state: 'pooled', expired_windows: [],
        next_read_at: now + 2700, manual_reading: null, reset_sources: { five_hour: 'Google hand reading' } } },
    { id: 'neon:work', provider: 'neon', ok: false, status: 'stale', stale: true, source: 'agy usage --json',
      observed_at: now - 7200, age_seconds: 7200, error: null,
      account: { label: 'work', identity: null, active: null, binding: 'operator label', plan: null },
      windows: [{ id: 'weekly', label: 'weekly', kind: 'weekly', unit: 'percent', used: null, limit: 100,
        remaining: null, percent_used: null, resets_at: now + 3600, reset_semantics: 'timestamp', scope: 'account', model: null }],
      provider_data: { measurement: 'native', observation_state: 'historical', expired_windows: [],
        observed_windows: [{ id: 'weekly', label: 'weekly', kind: 'weekly', unit: 'percent', used: 55, limit: 100,
          remaining: 45, percent_used: 55, resets_at: now + 3600, reset_semantics: 'timestamp', scope: 'account', model: null }],
        next_read_at: null, manual_reading: null, reset_sources: null } },
  ], generated_at: now - 60, refreshing: false, error: null, next_read_at: now + 2700 };
  const page = boot({ quotaRoute: (label) => ({ status: 200, body: { ...quota(label), neon } }) });
  let text = '';
  for (let i = 0; i < 30 && !/60% left/.test(text); i++) {
    await tick();
    text = page.ui.neonRows.children.map(node => node.outerHTML).join('|');
  }
  assert.match(text, /60% left/);
  assert.match(text, /80% left at last observation/);
  assert.match(text, /reset passed/);
  assert.match(text, /45% left at last observation/);
  assert.match(text, /historical/);
  assert.match(text, /current room unknown/);
  assert.match(text, /native last reading/);
  assert.match(text, /pooled estimated equivalent room/);
  assert.match(text, /not cash and not a named account/);
  assert.match(text, /room unknown/);
  assert.match(text, /operator-declared as personal/);
  assert.match(text, /not native identity verification/);
  assert.match(text, /operator-declared active login/);
  assert.match(text, /agy acp --login/);
  assert.match(text, /subscriptions use neon:LABEL --mode record/);
  assert.match(text, /Next native Neon read/);
  const before = page.requests.length, posts = page.requests.filter(request => request.method !== 'GET').length;
  page.api.get(page.ui.root).paintQuota();
  await tick();
  assert.equal(page.requests.length, before, 'Neon paint adds no request');
  assert.equal(posts, 0, 'Neon offers no switch or write');
  assert.equal(page.ui.neon.attrs['data-stale'], 'false');
  const missing = page.api.neonRows(undefined, now).map(node => node.outerHTML).join('|');
  assert.match(missing, /unknown/, 'an old server or missing block stays visibly unknown');
  const made = page.api.neonRows(neon, now);
  assert.equal(made.some(node => /button/i.test(String(node.className))), false, 'the builder creates no controls');
});

test('the mount rings the active login, selects its view and keeps both view buttons enabled', async () => {
  const page = boot();
  await tick();
  assert.equal(page.ui.current.textContent, 'Personal');
  assert.equal(page.ui.identity.textContent, 'personal@example.test · max');
  assert.equal(page.ui.personal.getAttribute('aria-pressed'), 'true');
  assert.equal(page.ui.work.getAttribute('aria-pressed'), 'false');
  assert.equal(page.ui.personal.disabled, false, 'the active account can be viewed');
  assert.equal(page.ui.work.disabled, false);
  assert.equal(page.ui.personal.getAttribute('data-active'), 'true');
  assert.equal(page.ui.switchButton.disabled, false);
  assert.equal(page.ui.status.textContent, '');
  assert.equal(page.storage.size, 0);
});

test('active-change: Claude quota follows a changed new-work default, retaining deliberate comparisons between changes', async () => {
  const page=boot({routes:[{status:200,body:accounts()},
    {status:200,body:accounts({selected:'work'})},
    {status:200,body:accounts({selected:'work'})},
    new Error('temporary status outage'),
    {status:200,body:accounts({selected:'work'})},
    {status:200,body:accounts({selected:'personal'})}]});
  await tick();const control=page.api.get(page.ui.root);
  await control.refresh(false);await tick();
  assert.equal(control.state.shown,'work');assert.match(page.ui.quotas.outerHTML,/12% used/);
  page.ui.personal.listeners.click();await tick();
  assert.equal(page.ui.root.getAttribute('data-viewing-inactive'),'true');
  assert.match(page.ui.viewing.textContent,/NOT the default for new work/);
  assert.equal(page.ui.work.getAttribute('data-active'),'true');
  assert.equal(page.ui.personal.getAttribute('aria-pressed'),'true');
  await control.refresh(false);await tick();assert.equal(control.state.shown,'personal');
  await control.refresh(false);await tick();
  assert.equal(page.ui.root.getAttribute('data-viewing-inactive'),'false');
  await control.refresh(false);await tick();assert.equal(control.state.shown,'personal','same default after an outage does not erase the comparison');
  await control.refresh(false);await tick();assert.equal(page.ui.root.getAttribute('data-viewing-inactive'),'false');
  assert.equal(page.requests.filter(r=>r.method==='POST').length,0);
});

test('active-change: Claude Use follows its public default readback without restarting or changing quota selection authority', async () => {
  const page=boot({routes:[{status:200,body:accounts()},
    {status:200,body:{action:'default_only',changed:true}},
    {status:200,body:accounts({selected:'work'})}]});
  await tick();const control=page.api.get(page.ui.root);
  await control.use('work');await tick();
  assert.equal(control.state.shown,'work');assert.equal(page.ui.work.getAttribute('aria-pressed'),'true');
  assert.equal(page.ui.root.getAttribute('data-viewing-inactive'),'false');
  const posts=page.requests.filter(r=>r.method==='POST');assert.equal(posts.length,1);
  assert.equal(posts[0].url,'/api/claude/account-default');
});

test('only explicit Switch posts the label and ID; the reply decides the outcome and no poll runs', async () => {
  const page = boot({ routes: [
    { status: 200, body: accounts() },
    { status: 202, body: { schemaVersion: 1, backend: 'claude-accounts', operation: operation('waiting') } },
    { status: 200, body: accounts() },
  ] });
  await tick();
  page.ui.work.listeners.click();
  await tick();
  assert.equal(page.requests.filter(r=>r.method==='POST').length,0);
  assert.match(page.ui.viewing.textContent,/Viewing Work · work@example\.test quota\nNOT the default for new work · Personal is default for new work/);
  page.ui.switchButton.listeners.click();
  await tick();
  const post = page.requests.find((request) => request.method === 'POST');
  assert.deepEqual(post.body, { schemaVersion: 1, backend: 'claude', account: 'work', operationId: 'op-1' });
  assert.deepEqual(Object.keys(post.body).sort(), ['account', 'backend', 'operationId', 'schemaVersion']);
  assert.equal(page.ui.personal.disabled, false);
  assert.equal(page.ui.work.disabled, false);
  assert.match(page.ui.status.textContent, /Last switch press · Work · waiting/);
  assert.match(page.ui.status.textContent, /not current default or migration evidence/);
  assert.equal(page.ui.root.getAttribute('data-phase'), 'waiting');
  assert.equal(page.ui.personal.getAttribute('data-active'), 'true');
  assert.equal(page.ui.cancel.hidden, false, 'a waiting switch can be cancelled');
  assert.equal(page.requests.some(r=>r.url.includes('operationId=')), false, 'no receipt poll exists');
  assert.equal(page.requests.filter(r=>r.url==='/api/claude/account-switch').length, 1, 'one POST only');
  assert.equal(page.events.at(-1).type, 'oc-account-switch');
  assert.equal(page.events.at(-1).detail.phase, 'waiting');
  assert.equal(page.storage.size, 0);
  assert.equal(page.ui.work.getAttribute('aria-pressed'), 'true');
});

test('a lost switch reply says the outcome is not known, never replays or polls, and re-reads status once', async () => {
  const page = boot({ routes: [
    { status: 200, body: accounts() },
    new Error('socket closed'),
    { status: 200, body: accounts() },
  ] });
  await tick();
  page.ui.work.listeners.click();
  page.ui.switchButton.listeners.click();
  await tick(); await tick();
  assert.equal(page.requests.filter(r=>r.method==='POST').length, 1, 'one POST, never replayed');
  assert.equal(page.requests.some(r=>r.url.includes('operationId=')), false, 'no operationId poll');
  assert.match(page.ui.status.textContent, /the switch reply was lost: its outcome is not known and nothing was replayed/);
  assert.equal(page.ui.root.getAttribute('data-phase'), 'not known');
  assert.equal(page.ui.personal.getAttribute('data-active'), 'true', 'the active ring came from a fresh status read, not the lost reply');
});

test('a non-OK switch refusal surfaces the server error and keeps the active ring', async () => {
  const page = boot({ routes: [
    { status: 200, body: accounts() },
    { status: 409, body: { error: 'another switch is already in progress' } },
    { status: 200, body: accounts() },
  ] });
  await tick();
  page.ui.work.listeners.click();
  page.ui.switchButton.listeners.click();
  await tick(); await tick();
  assert.equal(page.requests.filter(r=>r.method==='POST').length,1);
  assert.match(page.ui.status.textContent, /another switch is already in progress/);
  assert.equal(page.ui.personal.getAttribute('data-active'), 'true');
  assert.equal(page.ui.root.getAttribute('data-phase'), 'ready');
  assert.equal(page.ui.cancel.hidden, true);
  assert.equal(page.storage.size, 0);
});

test('an unavailable selector disables switching, not viewing, and says why', async () => {
  const page = boot({ routes: [
    { status: 200, body: accounts({ available: false, installed: false, error: 'the claude_accounts command is not installed in this checkout' }) },
  ] });
  await tick();
  assert.equal(page.ui.personal.disabled, false);
  assert.equal(page.ui.work.disabled, false);
  assert.equal(page.ui.switchButton.disabled,true);
  assert.equal(page.ui.current.textContent, '—');
  assert.match(page.ui.status.textContent, /not installed/);
  assert.equal(page.ui.root.getAttribute('data-phase'), 'unavailable');
});

test('a failed status read surfaces its visible error and removes the old active ring', async () => {
  const page = boot({ routes: [new Error('status socket closed')] });
  await tick(); await tick();
  assert.equal(page.ui.current.textContent, '—');
  assert.match(page.ui.status.textContent, /Claude account status could not be read: account status unreachable: status socket closed/);
  assert.equal(page.ui.root.getAttribute('data-phase'), 'unavailable');
  assert.equal(page.ui.personal.getAttribute('data-active'), 'false');
});

test('before the one-time enrollment it says how to enrol, and starts nothing', async () => {
  const page = boot({ routes: [{ status: 200, body: {
    schemaVersion: 1, backend: 'claude-accounts', status: 'ready', installed: true, available: true,
    labels: ['personal', 'work'], selected: { label: 'default', epoch: 0, identity: { email: 'dan@example.test', plan: 'max' } },
    accounts: [{ label: 'default', enrolled: true, identity: { email: 'dan@example.test', plan: 'max' }, active: true }],
    operation: null, error: null } }] });
  await tick();
  assert.equal(page.ui.current.textContent, 'Default');
  assert.equal(page.ui.personal.disabled, false);
  assert.equal(page.ui.work.disabled, false);
  assert.equal(page.ui.switchButton.disabled,false);
  assert.match(page.ui.status.textContent, /no other Claude account is enrolled yet/);
  assert.match(page.ui.status.textContent, /enroll ‹label› --email ‹email›/);
  assert.equal(page.ui.root.getAttribute('data-phase'), 'unconfigured');
  assert.equal(page.requests.filter((request) => request.method === 'POST').length, 0);
});

test('viewing either account uses its own quota and reset; green and orange remain independent', async () => {
  const page = boot(); await tick();
  page.ui.work.listeners.click(); await tick();
  assert.match(page.ui.quotas.outerHTML,/12% used/);
  assert.match(page.ui.quotas.outerHTML,/Resets in 2h/);
  assert.match(page.ui.quotaStatus.textContent,/Work quota · read 2 min ago/);
  assert.equal(page.ui.work.getAttribute('aria-pressed'),'true');
  assert.equal(page.ui.work.getAttribute('data-active'),'false');
  assert.equal(page.ui.personal.getAttribute('data-active'),'true');
  page.ui.personal.listeners.click(); await tick();
  assert.match(page.ui.quotas.outerHTML,/76% used/);
  assert.equal(page.requests.filter(r=>r.method==='POST').length,0);
});

test('late quota for the other account never replaces the viewed account', async () => {
  let release;
  const page=boot({quotaRoute:label=>label==='work'?new Promise(resolve=>release=()=>resolve({status:200,body:quota(label)})):
    Promise.resolve({status:200,body:quota(label)})});
  await tick();page.ui.work.listeners.click();page.ui.personal.listeners.click();
  release();await tick();
  assert.match(page.ui.quotas.outerHTML,/76% used/);
  assert.doesNotMatch(page.ui.quotas.outerHTML,/12% used/);
});

test('viewing either account never forces a provider read; only the Refresh button asks', async () => {
  const page = boot();
  await tick();
  page.ui.personal.listeners.click(); await tick();
  page.ui.work.listeners.click(); await tick();
  const usage = page.requests.filter(r => r.url.startsWith('/api/usage'));
  assert.ok(usage.length >= 2);
  assert.ok(usage.every(r => !r.url.includes('refresh=1')), 'opening or toggling only reads the cache');
  page.ui.refresh.listeners.click(); await tick();
  assert.ok(page.requests.some(r => r.url === '/api/usage?account=work&refresh=1'), 'the one deliberate Refresh asks');
  assert.ok(page.requests.every(r => !r.url.includes('renew=1')), 'no renew flag exists');
});

test('a deliberate Refresh during an in-flight passive read sends nothing and queues no second read', async () => {
  let release = null, deferredWork = false;
  const page = boot({ quotaRoute: (label, url) => {
    if (label === 'work' && !deferredWork) {
      deferredWork = true;
      return new Promise(resolve => { release = () => resolve({ status: 200, body: quota('work') }); });
    }
    return { status: 200, body: quota(label) };
  } });
  await tick();
  for (let i = 0; i < 20 && !release; i++) await tick();
  assert.ok(release, 'the passive work read is in flight');
  page.ui.work.listeners.click(); await tick();
  const before = page.requests.filter(request => request.url.startsWith('/api/usage')).length;
  page.ui.refresh.listeners.click();
  page.ui.refresh.listeners.click();
  assert.equal(page.requests.filter(request => request.url.startsWith('/api/usage')).length, before,
    'no second read while the passive read owns the account');
  release(); await tick(); await tick();
  assert.equal(page.requests.filter(request => request.url.includes('refresh=1')).length, 0,
    'no queued renewal or forced read survives the in-flight passive read');
});

test('a needs-login status retains historical Claude numbers and its account-named failure', async () => {
  const body = accounts();
  body.accounts.find(row => row.label === 'work').enrolled = false;
  const page = boot({ body, quotaRoute: label => {
    const data = quota(label);
    if (label === 'work') Object.assign(data.claude, {ok:false, stale:true, needs_login:true,
      error:'Claude account work needs login: native renewal failed'});
    return {status:200, body:data};
  }});
  await tick();
  page.api.get(page.ui.root).select('work');
  await tick();
  assert.equal(page.ui.work.disabled, false, 'historical viewing stays available');
  assert.match(page.ui.quotas.outerHTML, /12% used/);
  assert.match(page.ui.quotas.outerHTML, /work needs login/);
  assert.match(page.ui.quotas.children[0].className, /account-quota-stale/);
  assert.equal(page.requests.filter(r => r.method === 'POST').length, 0);
});

test('stale Claude quota is a prominent orange warning readable beside an inactive comparison', async () => {
  const page = boot({ quotaRoute: label => ({ status: 200, body: quotaLimited(label) }) });
  await tick();
  page.ui.work.listeners.click(); await tick();
  assert.equal(page.ui.root.getAttribute('data-viewing-inactive'), 'true');
  assert.match(page.ui.viewing.textContent, /NOT the default for new work/);
  const notice = page.ui.quotas.children[0];
  assert.ok(notice, 'the stale warning is the first quota row');
  assert.ok(String(notice.className).split(' ').includes('account-quota-stale'), 'stale uses the shared prominent notice class');
  assert.ok(String(notice.className).split(' ').includes('account-quota-note'));
  assert.match(notice.textContent, /Stale: the last reading/);
  assert.match(page.ui.quotas.outerHTML, /88% used/);
  assert.match(page.ui.quotas.outerHTML, /12% used/);
  assert.equal(page.ui.quotas.getAttribute('data-stale'), 'true');
  assert.match(page.ui.quotaStatus.textContent, /stale/);
});

test('a rate-limited Claude reading keeps its stale windows, says why and waits before asking again', async () => {
  const page = boot({ quotaRoute: label => ({ status: 200, body: quotaLimited(label) }) });
  await tick();
  const text = page.ui.quotas.outerHTML;
  assert.match(text, /88% used/);
  assert.match(text, /12% used/);
  assert.match(text, /Stale: the last reading/);
  assert.match(text, /Rate limited: next read in/);
  assert.match(page.ui.quotaStatus.textContent, /rate limited · next read in/);
  assert.match(page.ui.refresh.textContent, /^Waiting · /);
  page.ui.refresh.listeners.click(); await tick();
  assert.match(page.ui.refresh.textContent, /^Waiting · /, 'a manual Refresh during a live backoff says it is waiting');
  assert.doesNotMatch(page.ui.quotas.outerHTML, /Quota unavailable/);
});

test('a 429 before any Claude reading is a quiet note with the retry countdown, never unknown windows', async () => {
  const page = boot({ quotaRoute: label => ({ status: 200, body: quotaNoGood(label) }) });
  await tick();
  const text = page.ui.quotas.outerHTML;
  assert.match(text, /Quota unavailable: Claude quota refresh is waiting for the provider's retry time\. No reading yet\./);
  assert.match(text, /next read in/);
  assert.doesNotMatch(text, /0% used/);
  assert.match(page.ui.quotaStatus.textContent, /rate limited · next read in/);
  assert.match(page.ui.refresh.textContent, /^Waiting · /);
});

test('a foreign quota label is never displayed and a passed reset never shows its old percentage', async () => {
  const page=boot({quotaRoute:label=>({status:200,body:quota(label==='work'?'personal':label)})});
  await tick();page.ui.work.listeners.click();await tick();
  assert.match(page.ui.quotas.outerHTML,/account label mismatch/);
  const old=quota('personal');old.claude.windows[0].resets_at=old.now-1;
  const expired=boot({quotaRoute:()=>({status:200,body:old})});await tick();
  assert.match(expired.ui.quotas.outerHTML,/Reset passed · new reading needed/);
  assert.doesNotMatch(expired.ui.quotas.outerHTML,/76%/);
  const passed=expired.ui.quotas.children.find(row=>row.outerHTML.includes('Reset passed'));
  assert.ok(String(passed.children[2].className).split(' ').includes('account-quota-reset-passed'),'a passed reset uses the orange inline marker');
});

test('weekly-only readings show both weekly windows; either missing weekly stays unknown', async () => {
  const without=(label,keep)=>{const q=quota(label);q.claude.windows=q.claude.windows.filter(w=>keep.includes(w.label));return q;};
  const page=boot({quotaRoute:label=>({status:200,body:without(label,['weekly','Fable weekly'])})});
  await tick();
  assert.doesNotMatch(page.ui.quotas.outerHTML,/5-hour|— used/);
  assert.match(page.ui.quotas.outerHTML,/Weekly.*76% used.*Fable weekly.*56% used/);
  const weeklyOnly=boot({quotaRoute:label=>({status:200,body:without(label,['weekly'])})});
  await tick();
  assert.doesNotMatch(weeklyOnly.ui.quotas.outerHTML,/5-hour/);
  assert.match(weeklyOnly.ui.quotas.outerHTML,/Fable weekly.*— used.*Reset time unknown/);
  const scopedOnly=boot({quotaRoute:label=>({status:200,body:without(label,['Fable weekly'])})});
  await tick();
  assert.match(scopedOnly.ui.quotas.outerHTML,/Weekly.*— used.*Reset time unknown.*Fable weekly.*56% used/);
  assert.doesNotMatch(scopedOnly.ui.quotas.outerHTML,/5-hour/);
  const relabeled=boot({quotaRoute:label=>{const q=quota(label);q.claude.windows=[
    {kind:'weekly_all',label:'All-models cap',percent:44,resets_at:Date.now()/1000+7200},
    {kind:'weekly_scoped',label:'Mythos cap',percent:19,resets_at:Date.now()/1000+172800}];return {status:200,body:q};}});
  await tick();
  assert.match(relabeled.ui.quotas.outerHTML,/Weekly.*44% used.*Fable weekly.*19% used/);
});

test('every viewed Claude account shows its own monthly banked count, next expiry and observation without extra reads', async () => {
  const counts = {personal: 3, work: 1, third: 1}, clock = {now: meterNow * 1000};
  const page = boot({body: accounts({third: true}), clock, quotaRoute: label => {
    const data = quota(label);
    data.now = meterNow;
    Object.assign(data.claude, {observed_at: meterNow - 10,
      reset_credits: [{count: counts[label], expires_at: meterNow + 7200}],
      reset_credits_observed_at: meterNow - 600, reset_credits_age_seconds: 600});
    return {status: 200, body: data};
  }});
  await tick();
  const control = page.api.get(page.ui.root);
  const preloaded = page.requests.filter(r => r.url.startsWith('/api/usage')).length;
  assert.equal(preloaded, 3, 'the existing preload reads every enrolled label');
  const stamp = seconds => new Date(seconds * 1000).toLocaleString([],
    {month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', second: '2-digit', timeZoneName: 'short'});
  const expiry = new Date((meterNow + 7200) * 1000).toLocaleString([],
    {weekday: 'short', year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short'});
  for (const label of ['personal', 'work', 'third']) {
    control.select(label); await tick();
    const banked = page.ui.quotas.children.find(row => row.textContent.startsWith('Banked resets:'));
    assert.equal(banked.textContent, 'Banked resets: ' + counts[label] + ' · as of ' + stamp(meterNow - 600) +
      ' · next expiry ' + expiry);
    assert.equal(page.ui.personal.getAttribute('data-active'), 'true');
    assert.equal(page.ui.root.getAttribute('data-viewing-inactive'), String(label !== 'personal'));
  }
  const reads = page.requests.length;
  control.paintQuota();
  assert.equal(page.requests.length, reads, 'painting banked detail never polls');
  assert.equal(page.requests.filter(r => r.url.startsWith('/api/usage')).length, preloaded + 3,
    'only the existing preload and three account taps read quota');
  assert.ok(page.requests.every(r => r.method === 'GET' && !/refresh=1|renew=1/.test(r.url)));
  for (const file of ['index.html', 'm.html']) {
    const html = fs.readFileSync(path.join(__dirname, '../static', file), 'utf8');
    assert.match(html, /data-account-quotas/);
    assert.match(html, /src="\/?account-switch\.js"/, file + ' uses the same banked painter');
  }
});

test('banked grants remove expired counts, choose the earliest live expiry and trust only the server stale flag', async () => {
  const clock = {now: meterNow * 1000};
  const page = boot({clock, quotaRoute: label => {
    const data = quota(label);
    data.now = meterNow;
    Object.assign(data.claude, {stale: true, observed_at: meterNow - 900,
      reset_credits: [{count: 2, expires_at: meterNow + 7200}, {count: 20, expires_at: meterNow},
        {count: 1, expires_at: meterNow + 3600}],
      reset_credits_observed_at: meterNow - 3500, reset_credits_age_seconds: 3500});
    return {status: 200, body: data};
  }});
  await tick();
  const banked = () => page.ui.quotas.children.find(row => row.textContent.startsWith('Banked resets:'));
  assert.match(banked().textContent, /^Banked resets: 3 · as of/);
  assert.doesNotMatch(banked().textContent, /stale/, 'a server reading that is not reset_credits_stale keeps the count current');
  const expiry = new Date((meterNow + 3600) * 1000).toLocaleString([],
    {weekday: 'short', year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short'});
  assert.ok(banked().textContent.endsWith('next expiry ' + expiry));
  const reads = page.requests.length, original = banked().textContent;
  clock.now += 100000;
  page.api.get(page.ui.root).paintQuota();
  assert.equal(banked().textContent, original, 'elapsed browser time never restamps or stales the count');
  assert.equal(page.requests.length, reads);
});

for (const [name, credits, expected] of [
  ['empty list', [], /^Banked resets: 0 · as of/],
  ['missing list', null, /^Banked resets: unknown$/],
  ['invalid count', [{count: null, expires_at: meterNow + 3600}], /^Banked resets: unknown$/],
  ['missing expiry', [{count: 2, expires_at: null}], /^Banked resets: 2 · as of.*next expiry unknown$/],
]) test('banked reset ' + name + ' remains distinct from unknown or zero', async () => {
  const page = boot({clock: {now: meterNow * 1000}, quotaRoute: label => {
    const data = quota(label); data.now = meterNow;
    Object.assign(data.claude, {reset_credits: credits, reset_credits_observed_at: meterNow - 60});
    return {status: 200, body: data};
  }});
  await tick();
  const banked = page.ui.quotas.children.find(row => row.textContent.startsWith('Banked resets:'));
  assert.match(banked.textContent, expected);
});

test('Cancel while waiting posts exactly the saved operation and leaves Personal ringed', async () => {
  const cancelled=operation('cancelled','work','Switch cancelled; personal is still active');
  const page=boot({routes:[{status:200,body:accounts()},
    {status:202,body:{schemaVersion:1,backend:'claude-accounts',operation:operation('waiting')}},
    {status:200,body:accounts()},
    {status:200,body:{operation:cancelled}},
    {status:200,body:accounts()}]});
  await tick();
  page.ui.work.listeners.click(); await tick();
  assert.equal(page.ui.cancel.hidden,true,'no operation until an explicit Switch');
  page.ui.switchButton.listeners.click(); await tick(); await tick();
  assert.equal(page.ui.cancel.hidden,false);
  page.ui.cancel.listeners.click(); await tick(); await tick();
  const posts=page.requests.filter(r=>r.method==='POST');
  assert.equal(posts.length,2);
  assert.equal(posts[1].url,'/api/claude/account-switch/cancel');
  assert.deepEqual(posts[1].body,{schemaVersion:1,backend:'claude',operationId:'op-1'});
  assert.equal(page.ui.personal.getAttribute('data-active'),'true');
  assert.equal(page.ui.cancel.hidden,true);
  assert.match(page.ui.status.textContent,/cancelled/);
  assert.equal(page.storage.size,0);
});

test('a lost Cancel reply says the outcome is not known and never posts another switch', async () => {
  const page=boot({routes:[{status:200,body:accounts()},
    {status:202,body:{operation:operation('waiting')}},
    {status:200,body:accounts()},new Error('reply lost'),{status:200,body:accounts()}]});
  await tick();page.ui.work.listeners.click();await tick();
  page.ui.switchButton.listeners.click();await tick();await tick();
  page.ui.cancel.listeners.click();await tick();await tick();
  assert.equal(page.requests.filter(r=>r.method==='POST').length,2, 'the switch and its Cancel only');
  assert.match(page.ui.status.textContent, /Cancel reply lost; the switch outcome is not known: reply lost/);
  assert.equal(page.storage.size,0);
});

test('the polling cadence runs only while the page is visible and a visibilitychange reads once', async () => {
  let reads = 0;
  const page = boot({ statusRoute: () => { reads++; return { status: 200, body: accounts() }; } });
  await tick(); await tick();
  assert.equal(reads, 1, 'mount reads status once');
  const idle = page.timers.find(entry => entry && entry.ms === 60000);
  assert.ok(idle, 'the 60 s display refresh is scheduled');
  page.document.hidden = true;
  await page.fire(60000);
  assert.equal(reads, 1, 'a hidden page reads nothing');
  assert.ok(page.timers.some(entry => entry && entry.ms === 60000), 'the cadence is scheduled again');
  page.document.hidden = false;
  await page.fire(60000);
  assert.equal(reads, 2, 'a visible tick reads status');
  page.document.fire('visibilitychange');
  await tick(); await tick();
  assert.equal(reads, 3, 'becoming visible reads again');
});

// ---- The stateless Claude sign-in renewal surface over the same GET /api/claude/accounts answer.

const date = ms => new Date(ms).toISOString();
function healthStatus(now, { overall = 'ready', accountsSpec = null, lead = LEAD, reminderDays = 30 } = {}) {
  const body = accounts({ third: true });
  body.login_overall = overall;
  body.claude_login_warn_lead_s = lead / 1000;
  body.claude_signin_reminder_days = reminderDays;
  for (const row of body.accounts) {
    if (row.label === 'third') row.login = { status: 'signed_out', checked_at: '2026-06-01T12:00:00Z', detail: 'fixture signed out' };
    else if (row.label === 'work') row.login = { status: 'ready', login_expires_at: date(now + 20 * DAY), signed_in_at: date(now - 2 * DAY), checked_at: 'now' };
    else row.login = { status: 'ready', login_expires_at: date(now + 60 * DAY), signed_in_at: date(now - 2 * DAY), checked_at: 'now' };
  }
  for (const override of accountsSpec || []) rowAssign(body, override);
  return body;
}
function rowAssign(body, { label, login }) { body.accounts.find(row => row.label === label).login = login; }
const warningFor = (page, label) => page.ui.header.children[0]?.children.find(row => row.getAttribute('data-login-label') === label);

test('renewal warnings are stateless: signed-out and advance-expiry show at once; not_recorded is quiet; a failed read is its own error', async () => {
  const now = EARLY;
  let reply = { status: 200, body: healthStatus(now) };
  const page = boot({ clock: { now }, renewalRoute: () => { throw new Error('Unexpected renewal'); },
    statusRoute: () => reply });
  await tick(); await tick();
  const warnings = page.ui.header.children[0];
  assert.ok(warningFor(page, 'third'), 'a signed-out login shows immediately, with no grace timer');
  assert.match(warningFor(page, 'third').outerHTML, /Claude third · signed out/);
  assert.equal(warningFor(page, 'personal'), undefined, 'a ready login outside its lead is quiet');
  assert.equal(page.ui.header.children[1].hidden, true, 'the private panel is closed');

  // Ready login whose recorded expiry is inside the recorded lead shows an advance renewal box.
  reply = { status: 200, body: healthStatus(now, { accountsSpec: [{ label: 'personal', login: { status: 'ready', login_expires_at: date(now + 2 * DAY), checked_at: 'now' } }] }) };
  const control = page.api.get(page.ui.root);
  await control.refresh(false); await tick();
  const advance = warningFor(page, 'personal');
  assert.ok(advance, 'the recorded lead crossing shows the advance box at once');
  assert.match(advance.outerHTML, /Claude personal · renew sign-in ahead of expiry/);
  assert.match(advance.children[1].children[0].textContent, /Renew personal/);

  // No expiry recorded and a recorded signed_in_at older than the reminder shows a sign-in age reminder, not an expiry.
  reply = { status: 200, body: healthStatus(now, { accountsSpec: [{ label: 'personal', login: { status: 'ready', signed_in_at: date(now - 31 * DAY), checked_at: 'now' } },
    { label: 'work', login: { status: 'ready', login_expires_at: null, signed_in_at: date(now - 31 * DAY), checked_at: 'now' } }] }) };
  await control.refresh(false); await tick();
  assert.match(warningFor(page, 'work').outerHTML, /Claude work · sign-in age reminder/);
  assert.match(warningFor(page, 'work').outerHTML, /this is sign-in age, not an expiry date/);

  // login_overall not_recorded: nothing is known yet, so nothing pops.
  reply = { status: 200, body: { ...accounts({ third: true }), login_overall: 'not_recorded', accounts: accounts({ third: true }).accounts } };
  await control.refresh(false); await tick();
  assert.equal(page.ui.header.children[0].children.length, 0);
  assert.equal(page.ui.header.hidden, true);

  // login_overall unknown: one registry box.
  reply = { status: 200, body: { ...accounts(), login_overall: 'unknown', accounts: accounts().accounts } };
  await control.refresh(false); await tick();
  assert.equal(warningFor(page, null)?.getAttribute('data-login-mode') || page.ui.header.children[0].children[0].getAttribute('data-login-mode'), 'monthly');
  assert.match(page.ui.header.children[0].children[0].outerHTML, /Claude sign-in health unknown/);

  // A failed status read is the App read error, distinct from a sign-in verdict.
  reply = new Error('status socket down');
  await control.refresh(false); await tick(); await tick();
  const readError = page.ui.header.children[0].children[0];
  assert.equal(readError.getAttribute('data-login-mode'), 'read-error');
  assert.equal(readError.getAttribute('data-read-error'), 'true');
  assert.match(readError.outerHTML, /Claude accounts · read failed[\s\S]*status socket down[\s\S]*not a sign-in verdict/);
});

test('the private renewal surface starts one monthly flow, pastes the code once, and treats replies as its own outcome', async () => {
  const now = EARLY, secret = randomUUID() + '#' + randomUUID();
  let outcome = 'failed', received = 0, exact = true;
  const page = boot({ clock: { now }, statusRoute: () => ({ status: 200, body: healthStatus(now) }),
    renewalRoute: payload => {
      const { action, account, flowId, mode } = payload;
      const body = { label: account, flowId, mode, phase: 'cancelled' };
      if (action === 'start') Object.assign(body, { phase: 'awaiting_code', authorization_url: AUTH_LINK });
      if (action === 'paste') {
        received++;
        exact &&= payload.code === secret;
        body.phase = outcome;
      }
      return { status: 200, body };
    } });
  await tick(); await tick();
  assert.equal(page.ui.renewalControls.children[0].hidden, false);
  assert.equal(page.ui.renewalControls.children[0].textContent, 'Renew sign-in · personal · personal@example.test');
  const panel = page.ui.header.children[1], [top, message, authorize, form] = panel.children;
  const [field] = form.children;
  const start = () => warningFor(page, 'third').children[1].children[0].listeners.click();
  const paste = () => field.listeners.paste({ clipboardData: { getData: () => secret }, preventDefault() {} });
  const close = () => top.children[1].listeners.click();
  await start();
  assert.equal(authorize.href, AUTH_LINK);
  assert.match(authorize.textContent, /Open authorization for third · third@example.test ↗/);
  assert.match(top.children[0].textContent, /Renew Claude sign-in · third · third@example.test/);
  assert.equal(panel.hidden, false);
  paste();
  await tick(); await tick();
  assert.equal(received, 1);
  assert.ok(exact, 'only the private code is sent');
  assert.match(message.textContent, /Renewal not verified/);
  assert.equal(field.value, '');
  assert.ok(!JSON.stringify([...page.storage]).includes(secret) && !page.ui.header.outerHTML.includes(secret));
  outcome = 'verified';
  await start();
  paste();
  await tick(); await tick();
  assert.match(message.textContent, /Stored Max login verified/);
  close();
  await tick(); await tick();
  assert.equal(panel.hidden, true);
  const posts = page.requests.filter(row => row.method === 'POST' && row.url === '/api/claude/account-renewal');
  assert.ok(posts.every(row => row.body.mode === 'monthly' && row.body.account === 'third'));
  assert.equal(posts.filter(row => row.body.action === 'paste').length, 2);
  assert.ok(posts.some(row => row.body.action === 'close'));
  assert.ok(page.requests.every(row => !/renew=1|annual/i.test(row.url)));
});

test('a third enrolled label gets its own view button, quota and explicit Switch', async () => {
  const page = boot({ routes: [
    { status: 200, body: accounts({ third: true }) },
    { status: 202, body: { schemaVersion: 1, backend: 'claude-accounts', operation: operation('waiting', 'third') } },
  ], quotaRoute: label => ({ status: 200, body: quota(label, 21) }) });
  await tick();
  const third = page.ui.buttons.find(button => button.getAttribute('data-account') === 'third');
  assert.ok(third, 'the server-reported third label is offered');
  assert.equal(third.textContent, 'Third · third@example.test', 'the named label and its own email are visible');
  assert.equal(page.ui.personal.textContent, 'Personal · personal@example.test · default for new work');
  assert.equal(page.ui.work.textContent, 'Work · work@example.test');
  assert.equal(third.getAttribute('aria-pressed'), 'false');
  third.listeners.click();
  await tick();
  assert.match(page.ui.viewing.textContent, /Viewing Third · third@example\.test quota\nNOT the default for new work · Personal is default for new work/);
  assert.match(page.ui.quotas.outerHTML, /21% used/, 'the third account reads its own quota');
  assert.equal(page.ui.switchButton.disabled, false, 'Switch is offered for the viewed non-active account');
  assert.equal(page.ui.switchButton.textContent, 'Move everything now (restart) · Third · third@example.test');
  assert.equal(page.ui.buttonRow.children.find(button => button.getAttribute('data-account-default') !== null).textContent,
    'Use Third · third@example.test for new work');
  assert.equal(page.requests.filter(request => request.url.startsWith('/api/claude/accounts')).length, 1);
  page.ui.switchButton.listeners.click();
  await tick();
  const post = page.requests.find(request => request.method === 'POST');
  assert.deepEqual(post.body, { schemaVersion: 1, backend: 'claude', account: 'third', operationId: 'op-1' });
});

test('a missing Claude row email leaves its label usable without borrowing the default email', async () => {
  const body = accounts({ third: true });
  delete body.accounts[2].identity.email;
  const page = boot({ body });
  await tick();
  const third = page.ui.buttons.find(button => button.getAttribute('data-account') === 'third');
  assert.equal(third.textContent, 'Third');
  third.listeners.click();
  await tick();
  assert.match(page.ui.viewing.textContent, /^Viewing Third quota/);
  assert.equal(page.ui.switchButton.textContent, 'Move everything now (restart) · Third');
  assert.equal(page.ui.switchButton.disabled, false);
});

test('the selected third label drives the default view, never a fixed personal default', async () => {
  const page = boot({ body: accounts({ selected: 'third', third: true }) });
  await tick();
  assert.equal(page.ui.current.textContent, 'Third');
  assert.equal(page.ui.identity.textContent, 'third@example.test · max');
  const third = page.ui.buttons.find(button => button.getAttribute('data-account') === 'third');
  assert.equal(third.getAttribute('aria-pressed'), 'true');
  assert.equal(third.getAttribute('data-active'), 'true');
  assert.equal(page.ui.personal.getAttribute('data-active'), 'false');
  assert.equal(page.ui.switchButton.disabled, false, 'restart may move older processes to the same default');
});

test('every non-active enrolled account is a Switch destination, without a three-account cap', async () => {
  const body = accounts({ third: true });
  body.accounts.push({ label: 'fourth-4', enrolled: true, identity: {} });
  body.labels.push('fourth-4');
  for (const label of ['work', 'third', 'fourth-4']) {
    const page = boot({ body, routes: [
      { status: 200, body },
      { status: 202, body: { operation: operation('waiting', label) } },
    ] });
    await tick();
    page.ui.buttons.find(button => button.getAttribute('data-account') === label).listeners.click();
    assert.equal(page.ui.switchButton.disabled, false, label);
    page.ui.switchButton.listeners.click();
    await tick();
    assert.equal(page.requests.find(request => request.method === 'POST').body.account, label);
  }
});

test('new enrollments appear on refresh and static labels absent from status stay hidden', async () => {
  const third = accounts({ third: true, selected: 'third' });
  const onlyThird = { ...third, accounts: third.accounts.filter(row => row.label === 'third'), labels: ['third'] };
  const page = boot({ routes: [{ status: 200, body: onlyThird }, { status: 200, body: third }] });
  await tick();
  assert.equal(page.ui.personal.hidden, true);
  assert.equal(page.ui.work.hidden, true);
  assert.equal(page.ui.current.textContent, 'Third');
  await page.api.get(page.ui.root).refresh(false);
  await tick();
  assert.equal(page.ui.personal.hidden, false);
  assert.equal(page.ui.work.hidden, false);
  assert.equal(page.ui.buttons.filter(button => button.getAttribute('data-account') === 'third').length, 1);
  page.ui.work.listeners.click();
  assert.equal(page.ui.switchButton.textContent, 'Move everything now (restart) · Work · work@example.test');
  assert.equal(page.ui.switchButton.disabled, false);
});
